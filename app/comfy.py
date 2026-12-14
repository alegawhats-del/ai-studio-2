"""Работа с ComfyUI: выбор воркфлоу, подстановка промта/картинок/размеров, очередь, результаты."""
import asyncio
import json
import mimetypes
import os
import random
import re
import time
import uuid

import httpx

from . import db, sched

COMFY_URL = os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
WORKFLOW_DIR = os.environ.get(
    "AISTUDIO_WORKFLOWS",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "workflows"),
)
CLIENT_ID = "ai-studio-" + uuid.uuid4().hex[:8]
POLL_INTERVAL = 2.0
JOB_TIMEOUT = {"image": 20 * 60, "video": 90 * 60}

# Слоты воркфлоу: имя файла -> описание
SLOTS = {
    "image_gen": "Фото: генерация по тексту (без загруженных фото)",
    "image_edit": "Фото: редактирование, 1 фото",
    "image_edit_2": "Фото: редактирование, 2 фото",
    "image_edit_3": "Фото: редактирование, 3 фото",
    "video_t2v": "Видео: по тексту (без фото)",
    "video_i2v": "Видео: из фото",
    "video_flf2v": "Видео: первый и последний кадр (2 фото)",
    "video_kf3": "Видео: 3 ключевых кадра (начало, середина, конец)",
    "video_kf4": "Видео: 4 ключевых кадра",
}
SLOT_IMAGES = {"image_edit": 1, "image_edit_2": 2, "image_edit_3": 3, "video_i2v": 1, "video_flf2v": 2, "video_kf3": 3, "video_kf4": 4}


def pick_images(slot: str, files: list) -> list:
    """Какие из приложенных фото уйдут в воркфлоу: первый и последний кадр сохраняются всегда,
    промежуточные берутся равномерно, если слот принимает меньше кадров, чем приложено."""
    need = SLOT_IMAGES.get(slot, len(files))
    n = len(files)
    if n <= need or not slot.startswith("video"):
        return files[:need]
    if need == 1:
        return files[:1]
    idx = sorted({round(i * (n - 1) / (need - 1)) for i in range(need)})
    return [files[i] for i in idx]


_FRAME_HINTS = (
    (re.compile(r"first|start|begin|нач|перв", re.I), 0),
    (re.compile(r"last|end|final|конеч|конец|послед", re.I), 9999),
    (re.compile(r"mid|серед|промеж", re.I), 5000),
)


def _frame_rank(node):
    """Порядок кадра по заголовку узла Load Image: «Кадр 2», «Frame 3», First/Last, Начало/Конец."""
    t = _title(node)
    m = re.search(r"(?:кадр|frame|image|фото|keyframe)\s*#?\s*(\d+)", t, re.I)
    if m:
        return int(m.group(1)) * 10
    for rx, rank in _FRAME_HINTS:
        if rx.search(t):
            return rank
    return None

ASPECTS = {"9:16": (9, 16), "16:9": (16, 9), "1:1": (1, 1), "4:5": (4, 5), "3:4": (3, 4)}
TEXT_KEYS = ("text", "prompt", "positive_prompt", "string", "value", "text_g", "text_l")

os.makedirs(WORKFLOW_DIR, exist_ok=True)

_tasks: dict[int, asyncio.Task] = {}


# ---------------- воркфлоу ----------------

def slot_path(slot: str) -> str:
    return os.path.join(WORKFLOW_DIR, f"{slot}.json")


def load_slot(slot: str):
    p = slot_path(slot)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def validate_api_workflow(wf) -> str | None:
    """Возвращает текст ошибки или None."""
    if not isinstance(wf, dict):
        return "Файл не похож на воркфлоу ComfyUI"
    if "nodes" in wf and "links" in wf:
        return "Это обычный формат. В ComfyUI нужно сохранять через Workflow → Export (API)"
    if not wf or not all(isinstance(v, dict) and "class_type" in v for v in wf.values()):
        return "Не найден API-формат (у каждого узла должен быть class_type)"
    return None


def is_link(v) -> bool:
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], (str, int)) and isinstance(v[1], int)


def _node_sort_key(nid: str):
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[:_.]", str(nid)))


def _title(node) -> str:
    return (node.get("_meta") or {}).get("title", "") or ""


def _is_negative(node) -> bool:
    t = (_title(node) + " " + node.get("class_type", "")).lower()
    return "negative" in t or "негатив" in t


def _is_system(node) -> bool:
    t = _title(node).lower()
    return "system" in t or "систем" in t


def _bfs_text(wf, starts):
    """Идём вверх по связям от стартовых узлов и собираем строковые поля промта.
    Не ходим по входам negative, пропускаем узлы с заголовками system/negative.
    Узел, в котором нашлась строка, дальше не раскрываем."""
    targets, seen, queue = [], set(), [str(s) for s in starts]
    while queue:
        nid = queue.pop(0)
        if nid in seen or nid not in wf:
            continue
        seen.add(nid)
        node = wf[nid]
        if _is_system(node) or _is_negative(node):
            continue
        inputs = node.get("inputs", {})
        found = [(nid, k) for k in TEXT_KEYS if isinstance(inputs.get(k), str)]
        if found:
            targets += found[:1]
            continue
        for k, v in inputs.items():
            if "negative" in k.lower():
                continue
            if is_link(v):
                queue.append(str(v[0]))
    return targets


def find_prompt_targets(wf):
    ordered = sorted(wf.items(), key=lambda x: _node_sort_key(x[0]))
    # 1) явная метка: узел с заголовком Prompt / PROMPT / Positive Prompt / Промт
    explicit = [nid for nid, n in ordered if _title(n).strip().lower() in ("prompt", "промт", "промпт", "positive prompt")]
    if explicit:
        t = _bfs_text(wf, explicit)
        if t:
            return list(dict.fromkeys(t))
    # 2) от сэмплеров/гайдеров вверх по positive
    starts = []
    for nid, node in ordered:
        inputs = node.get("inputs", {})
        if is_link(inputs.get("positive")):
            starts.append(str(inputs["positive"][0]))
        elif "Guider" in node.get("class_type", "") and is_link(inputs.get("conditioning")):
            starts.append(str(inputs["conditioning"][0]))
    t = _bfs_text(wf, starts)
    if t:
        return list(dict.fromkeys(t))
    # 3) запасной вариант: первый текстовый энкодер не-негатив со строкой
    for nid, node in ordered:
        if "TextEncode" in node.get("class_type", "") and not _is_negative(node):
            for k in TEXT_KEYS:
                if isinstance(node.get("inputs", {}).get(k), str):
                    return [(nid, k)]
    return []


def find_image_nodes(wf):
    nodes = [
        nid
        for nid, node in sorted(wf.items(), key=lambda x: _node_sort_key(x[0]))
        if node.get("class_type") in ("LoadImage", "LoadImageOutput") and "image" in node.get("inputs", {})
    ]
    ranks = {nid: _frame_rank(wf[nid]) for nid in nodes}
    if nodes and all(r is not None for r in ranks.values()):  # все узлы подписаны: порядок кадров по подписям
        nodes.sort(key=lambda nid: (ranks[nid], _node_sort_key(nid)))
    return nodes


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def find_size_nodes(wf):
    """Узлы, где ширина и высота заданы числами прямо в узле."""
    return [nid for nid, n in wf.items() if _num(n.get("inputs", {}).get("width")) and _num(n.get("inputs", {}).get("height"))]


def find_size_primitives(wf):
    """Пара примитивов с заголовками Width / Height."""
    w = h = None
    for nid, n in wf.items():
        t = _title(n).strip().lower()
        v = n.get("inputs", {}).get("value")
        if _num(v):
            if t in ("width", "ширина"):
                w = nid
            elif t in ("height", "высота"):
                h = nid
    return (w, h) if w and h else None


ASPECT_STR = re.compile(r"^\s*(\d+)\s*:\s*(\d+)")


def find_aspect_combos(wf):
    res = []
    for nid, n in wf.items():
        for k, v in n.get("inputs", {}).items():
            if isinstance(v, str) and ASPECT_STR.match(v) and "aspect" in (k.lower() + n.get("class_type", "").lower() + "resolution"):
                res.append((nid, k))
    return res


def find_duration_nodes(wf):
    return [
        nid
        for nid, n in wf.items()
        if re.search(r"duration|длительн|seconds|секунд", _title(n), re.I) and _num(n.get("inputs", {}).get("value"))
    ]


def find_length_nodes(wf):
    res = []
    for nid, node in wf.items():
        i = node.get("inputs", {})
        ct = node.get("class_type", "")
        if _num(i.get("length")) and ("width" in i or "Video" in ct or "LTX" in ct):
            res.append(nid)
    return res


def find_batch_nodes(wf):
    return [nid for nid, n in wf.items() if _num(n.get("inputs", {}).get("batch_size")) and ("width" in n.get("inputs", {}) or "Latent" in n.get("class_type", ""))]


def find_enhance_nodes(wf):
    return [
        nid
        for nid, n in wf.items()
        if re.search(r"enhance|улучш|upsampl", _title(n), re.I) and isinstance(n.get("inputs", {}).get("value"), bool)
    ]


def find_megapixel_nodes(wf):
    return [nid for nid, n in wf.items() if _num(n.get("inputs", {}).get("megapixels"))]


def find_bbox_nodes(wf):
    return [nid for nid, n in wf.items() if "BoundingBox" in n.get("class_type", "")]


def find_fps(wf):
    for node in wf.values():
        t = _title(node).lower()
        v = node.get("inputs", {}).get("value")
        if ("frame rate" in t or "fps" in t) and _num(v) and v > 0:
            return float(v)
    for node in wf.values():
        for k in ("frame_rate", "fps"):
            v = node.get("inputs", {}).get(k)
            if _num(v) and v > 0:
                return float(v)
    return 24.0


def describe_bindings(wf) -> dict:
    """Что именно приложение будет менять в воркфлоу — для админки."""
    def lbl(n):
        t = _title(wf[n])
        return f"{n} {wf[n]['class_type']}" + (f" «{t}»" if t else "")
    prim = find_size_primitives(wf)
    size = [f"{lbl(n)} {wf[n]['inputs']['width']}x{wf[n]['inputs']['height']}" for n in find_size_nodes(wf)]
    if prim:
        size.append(f"{lbl(prim[0])} + {lbl(prim[1])}")
    size += [f"{lbl(n)}.{k} = {wf[n]['inputs'][k]}" for n, k in find_aspect_combos(wf)]
    dur = [f"{lbl(n)} (секунды)" for n in find_duration_nodes(wf)] or [f"{lbl(n)} (кадры)" for n in find_length_nodes(wf)]
    return {
        "prompt": [f"{lbl(n)}.{k}" for n, k in find_prompt_targets(wf)],
        "images": [lbl(n) for n in find_image_nodes(wf)],
        "size": size,
        "length": dur,
        "fps": find_fps(wf),
        "bboxes": [lbl(n) for n in find_bbox_nodes(wf)],
        "batch": [lbl(n) for n in find_batch_nodes(wf)],
        "enhance": [lbl(n) for n in find_enhance_nodes(wf)],
        "megapixels": [lbl(n) for n in find_megapixel_nodes(wf)],
        "seeds": sum(1 for n in wf.values() for k in ("seed", "noise_seed") if _num(n.get("inputs", {}).get(k))),
    }


def _round(x, m=32):
    return max(m, int(round(x / m)) * m)


def _ratio_for(options: dict, image_sizes: list):
    """Возвращает (w, h) пропорции или None (оставить как в шаблоне)."""
    aspect = options.get("aspect") or "auto"
    if aspect in ASPECTS:
        return ASPECTS[aspect]
    if aspect == "auto" and image_sizes:
        return image_sizes[0]
    return None


def _fit(area, ratio):
    rw, rh = ratio
    h = (area * rh / rw) ** 0.5
    w = h * rw / rh
    return _round(w), _round(h)


def _closest_option(opts, ratio):
    target = ratio[0] / ratio[1]
    best, err = None, 1e9
    for o in opts:
        m = ASPECT_STR.match(str(o))
        if not m:
            continue
        r = int(m.group(1)) / max(1, int(m.group(2)))
        e = abs(r - target) / target
        if e < err:
            best, err = o, e
    return best


def patch_workflow(wf, prompt, images, options, mode, image_sizes=None, combo_options=None):
    """images — имена файлов в ComfyUI, image_sizes — [(w,h)] исходных фото,
    combo_options — {(class_type, key): [варианты]} из /object_info."""
    wf = json.loads(json.dumps(wf))
    image_sizes = image_sizes or []
    combo_options = combo_options or {}
    targets = find_prompt_targets(wf)
    if not targets:
        raise RuntimeError("В воркфлоу не найден узел промта. Назови узел с текстом промта «Prompt» и загрузи заново.")
    for nid, k in targets:
        wf[nid]["inputs"][k] = prompt

    img_nodes = find_image_nodes(wf)
    if images:
        if not img_nodes:
            raise RuntimeError("В воркфлоу нет узла Load Image, а фото приложено")
        for i, nid in enumerate(img_nodes):
            wf[nid]["inputs"]["image"] = images[min(i, len(images) - 1)]

    for nid in find_bbox_nodes(wf):
        for k, v in wf[nid]["inputs"].items():
            if isinstance(v, list) and not is_link(v):
                wf[nid]["inputs"][k] = []

    for node in wf.values():
        inputs = node.get("inputs", {})
        for k in ("seed", "noise_seed"):
            if _num(inputs.get(k)):
                inputs[k] = random.randint(1, 2**48)

    ratio = _ratio_for(options, image_sizes)
    mp = options.get("quality") if mode == "image" else None
    mp = float(mp) if _num(mp) and 0.5 <= float(mp) <= 4 else None
    if ratio or mp:
        for nid in find_size_nodes(wf):
            i = wf[nid]["inputs"]
            area = mp * 1048576 if mp else i["width"] * i["height"]
            i["width"], i["height"] = _fit(area, ratio or (i["width"], i["height"]))
        prim = find_size_primitives(wf)
        if prim:
            wi, hi = wf[prim[0]]["inputs"], wf[prim[1]]["inputs"]
            area = mp * 1048576 if mp else wi["value"] * hi["value"]
            wi["value"], hi["value"] = _fit(area, ratio or (wi["value"], hi["value"]))
    if ratio:
        for nid, k in find_aspect_combos(wf):
            opts = combo_options.get((wf[nid]["class_type"], k)) or []
            best = _closest_option(opts, ratio)
            if best:
                wf[nid]["inputs"][k] = best
    if mp:
        for nid in find_megapixel_nodes(wf):
            wf[nid]["inputs"]["megapixels"] = mp

    count = options.get("count")
    if mode == "image" and _num(count) and 1 <= int(count) <= 4:
        for nid in find_batch_nodes(wf):
            wf[nid]["inputs"]["batch_size"] = int(count)

    if isinstance(options.get("enhance"), bool):
        for nid in find_enhance_nodes(wf):
            wf[nid]["inputs"]["value"] = options["enhance"]

    if mode == "video":
        sec = options.get("duration")
        if _num(sec) and 1 <= sec <= 30:
            dnodes = find_duration_nodes(wf)
            if dnodes:
                for nid in dnodes:
                    wf[nid]["inputs"]["value"] = int(sec)
            else:
                fps = find_fps(wf)
                frames = int(round(sec * fps / 8)) * 8 + 1
                for nid in find_length_nodes(wf):
                    wf[nid]["inputs"]["length"] = frames
    return wf


def choose_slot(mode: str, n_images: int) -> str:
    if mode == "image":
        if n_images == 0:
            return "image_gen" if os.path.exists(slot_path("image_gen")) else ""
        for n in range(min(n_images, 3), 1, -1):
            if os.path.exists(slot_path(f"image_edit_{n}")):
                return f"image_edit_{n}"
        return "image_edit" if os.path.exists(slot_path("image_edit")) else ""
    if mode == "video":
        if n_images == 0:
            return "video_t2v" if os.path.exists(slot_path("video_t2v")) else ""
        for n in range(min(n_images, 4), 2, -1):
            if os.path.exists(slot_path(f"video_kf{n}")):
                return f"video_kf{n}"
        if n_images >= 2 and os.path.exists(slot_path("video_flf2v")):
            return "video_flf2v"
        return "video_i2v" if os.path.exists(slot_path("video_i2v")) else ""
    return ""


def slots_status():
    return {s: os.path.exists(slot_path(s)) for s in SLOTS}


# ---------------- HTTP к ComfyUI ----------------

def _client(timeout=30.0):
    return httpx.AsyncClient(base_url=COMFY_URL, timeout=timeout)


async def health() -> bool:
    try:
        async with _client(3) as c:
            r = await c.get("/system_stats")
            return r.status_code == 200
    except Exception:
        return False


async def upload_image(path: str) -> str:
    ext = os.path.splitext(path)[1] or ".png"
    name = f"aistudio_{uuid.uuid4().hex}{ext}"
    mime = mimetypes.guess_type(name)[0] or "image/png"
    async with _client(120) as c:
        with open(path, "rb") as f:
            r = await c.post(
                "/upload/image",
                files={"image": (name, f, mime)},
                data={"overwrite": "true", "type": "input"},
            )
    r.raise_for_status()
    j = r.json()
    return f"{j['subfolder']}/{j['name']}" if j.get("subfolder") else j["name"]


def image_size(path: str):
    try:
        from PIL import Image, ImageOps

        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            return im.size
    except Exception:
        return None


def _parse_combo(spec):
    """Варианты выбора из описания входа /object_info (старый и новый формат)."""
    if isinstance(spec, list) and spec:
        if isinstance(spec[0], list):
            return spec[0]
        if spec[0] == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
            return spec[1].get("options") or []
    return []


async def fetch_combo_options(wf) -> dict:
    res = {}
    need = find_aspect_combos(wf)
    if not need:
        return res
    classes = {wf[n]["class_type"] for n, _ in need}
    async with _client(15) as c:
        for cls in classes:
            try:
                r = await c.get(f"/object_info/{cls}")
                info = (r.json() or {}).get(cls, {}).get("input", {})
            except Exception:
                continue
            for group in ("required", "optional"):
                for key, spec in (info.get(group) or {}).items():
                    opts = _parse_combo(spec)
                    if opts:
                        res[(cls, key)] = opts
    return res


async def queue_position(prompt_id: str):
    """0 = выполняется сейчас, N = место в очереди, None = нет в очереди."""
    try:
        async with _client(5) as c:
            r = await c.get("/queue")
            j = r.json()
    except Exception:
        return None
    for item in j.get("queue_running", []):
        if len(item) > 1 and item[1] == prompt_id:
            return 0
    pending = sorted(j.get("queue_pending", []), key=lambda x: x[0])
    for idx, item in enumerate(pending):
        if len(item) > 1 and item[1] == prompt_id:
            return idx + 1
    return None


async def cancel(prompt_id: str):
    pos = await queue_position(prompt_id)
    async with _client(10) as c:
        if pos == 0:
            await c.post("/interrupt", json={"prompt_id": prompt_id})
        elif pos:
            await c.post("/queue", json={"delete": [prompt_id]})


def _error_text(hist) -> str:
    for m in (hist.get("status") or {}).get("messages", []) or []:
        if isinstance(m, list) and len(m) == 2 and m[0] == "execution_error":
            d = m[1] or {}
            return f"{d.get('node_type', '')}: {d.get('exception_message', '').strip()}"[:800]
        if isinstance(m, list) and len(m) == 2 and m[0] == "execution_interrupted":
            return "Остановлено"
    return "Ошибка генерации"


def _collect_outputs(hist):
    items = []
    for node_out in (hist.get("outputs") or {}).values():
        for key, val in node_out.items():
            if isinstance(val, list):
                for it in val:
                    if isinstance(it, dict) and it.get("filename") and it.get("type", "output") == "output":
                        items.append(it)
    return items


async def _download_output(item, user_id: int) -> str:
    params = {"filename": item["filename"], "subfolder": item.get("subfolder", ""), "type": item.get("type", "output")}
    ext = os.path.splitext(item["filename"])[1].lower() or ".bin"
    fid = uuid.uuid4().hex
    path = os.path.join(db.user_dir(user_id), f"{fid}{ext}")
    async with _client(600) as c:
        async with c.stream("GET", "/view", params=params) as r:
            r.raise_for_status()
            with open(path, "wb") as f:
                async for chunk in r.aiter_bytes(1 << 20):
                    f.write(chunk)
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    db.add_file(fid, user_id, path, mime, "output", item["filename"])
    return fid


# ---------------- выполнение задачи ----------------

async def run_job(mid: int):
    msg = db.get_message(mid)
    if not msg:
        return
    user_id = db.chat_owner(msg["chat_id"])
    job = msg["job"] or {}
    mode = msg["mode"]
    held = False
    try:
        if not job.get("prompt_id"):
            slot = job["slot"]
            wf = load_slot(slot)
            if wf is None:
                raise RuntimeError(f"Нет воркфлоу {slot}.json")
            comfy_images, sizes = [], []
            for fid in job.get("attachments", []):
                f = db.get_file(fid)
                if not f or f["user_id"] != user_id:
                    raise RuntimeError("Файл не найден")
                sizes.append(image_size(f["path"]))
                comfy_images.append(await upload_image(f["path"]))
            combos = await fetch_combo_options(wf)
            patched = patch_workflow(
                wf, job["prompt"], comfy_images, msg["options"], mode, image_sizes=[s for s in sizes if s], combo_options=combos
            )
            await sched.media.acquire(user_id, mid)  # очередь по кругу между пользователями
            held = True
            cur = db.get_message(mid)
            if not cur or cur["status"] == "canceled":
                return
            async with _client(60) as c:
                r = await c.post("/prompt", json={"prompt": patched, "client_id": CLIENT_ID})
            if r.status_code != 200:
                try:
                    j = r.json()
                    err = j.get("error", {}).get("message", "") or str(j)[:500]
                    ne = j.get("node_errors") or {}
                    if ne:
                        first = next(iter(ne.values()))
                        details = "; ".join(e.get("details", "") or e.get("message", "") for e in first.get("errors", []))
                        err += f" — {first.get('class_type', '')}: {details}"
                except Exception:
                    err = r.text[:500]
                raise RuntimeError(f"ComfyUI отклонил задачу: {err}")
            job["prompt_id"] = r.json()["prompt_id"]
            job["submitted"] = time.time()
            db.update_message(mid, job=job, status="queued")

        pid = job["prompt_id"]
        started = job.get("submitted", time.time())
        timeout = JOB_TIMEOUT.get(mode, 3600)
        while True:
            cur = db.get_message(mid)
            if not cur or cur["status"] == "canceled":
                return
            async with _client(30) as c:
                r = await c.get(f"/history/{pid}")
            hist = (r.json() or {}).get(pid) if r.status_code == 200 else None
            if hist:
                st = hist.get("status") or {}
                if st.get("status_str") == "error":
                    raise RuntimeError(_error_text(hist))
                if st.get("completed") or st.get("status_str") == "success":
                    items = _collect_outputs(hist)
                    if not items:
                        raise RuntimeError("Генерация завершилась, но файлов на выходе нет (проверь узел сохранения в воркфлоу)")
                    fids = [await _download_output(it, user_id) for it in items]
                    db.update_message(mid, outputs=fids, status="done", error="")
                    return
            else:
                pos = await queue_position(pid)
                if pos == 0 and cur["status"] != "running":
                    job["started"] = time.time()
                    db.update_message(mid, status="running", job=job)
                elif pos is None and time.time() - started > 30:
                    # нет ни в очереди, ни в истории — ComfyUI перезапускался
                    async with _client(30) as c:
                        r2 = await c.get(f"/history/{pid}")
                    if not ((r2.json() or {}).get(pid) if r2.status_code == 200 else None):
                        raise RuntimeError("Задача потерялась (ComfyUI перезапускался). Отправь ещё раз.")
            if time.time() - started > timeout:
                await cancel(pid)
                raise RuntimeError("Слишком долго — задача остановлена по таймауту")
            await asyncio.sleep(POLL_INTERVAL)
    except asyncio.CancelledError:
        raise
    except httpx.ConnectError:
        db.update_message(mid, status="error", error="ComfyUI недоступен. Сообщи администратору.")
    except Exception as e:  # noqa: BLE001
        cur = db.get_message(mid)
        if cur and cur["status"] != "canceled":
            db.update_message(mid, status="error", error=str(e)[:1000])
    finally:
        sched.media.cancel(mid) if not held else sched.media.release(mid)
        _tasks.pop(mid, None)


async def generate_direct(user_id: int, mode: str, prompt: str, image_paths: list, options: dict, key: str, on_state=None) -> list:
    """Генерация для инструментов агента: без сообщения в чате, в ту же очередь видеокарты.
    Возвращает id файлов результата. on_state(text) сообщает «в очереди / рисует»."""
    slot = choose_slot(mode, len(image_paths))
    if not slot:
        raise RuntimeError("Этот режим не настроен: нет нужного воркфлоу (Админка → Воркфлоу)")
    image_paths = pick_images(slot, image_paths)
    sizes = [image_size(p) for p in image_paths]
    names = [await upload_image(p) for p in image_paths]
    wf = load_slot(slot)
    if wf is None:
        raise RuntimeError(f"Нет воркфлоу {slot}.json")
    patched = patch_workflow(wf, prompt, names, options, mode, image_sizes=[s for s in sizes if s], combo_options=await fetch_combo_options(wf))
    if on_state:
        await on_state("ждёт очереди видеокарты")
    await sched.media.acquire(user_id, key)
    pid = None
    try:
        async with _client(60) as c:
            r = await c.post("/prompt", json={"prompt": patched, "client_id": CLIENT_ID})
        if r.status_code != 200:
            raise RuntimeError(f"ComfyUI отклонил задачу: {r.text[:400]}")
        pid = r.json()["prompt_id"]
        started, timeout, said = time.time(), JOB_TIMEOUT.get(mode, 3600), ""
        while True:
            async with _client(30) as c:
                r = await c.get(f"/history/{pid}")
            hist = (r.json() or {}).get(pid) if r.status_code == 200 else None
            if hist:
                st = hist.get("status") or {}
                if st.get("status_str") == "error":
                    raise RuntimeError(_error_text(hist))
                if st.get("completed") or st.get("status_str") == "success":
                    items = _collect_outputs(hist)
                    if not items:
                        raise RuntimeError("Генерация завершилась, но файлов на выходе нет")
                    return [await _download_output(it, user_id) for it in items]
            elif on_state:
                pos = await queue_position(pid)
                txt = "рисует" if pos == 0 else f"в очереди ComfyUI: {pos}" if pos else ""
                if txt and txt != said:
                    said = txt
                    await on_state(txt)
            if time.time() - started > timeout:
                raise RuntimeError("Слишком долго, задача остановлена по таймауту")
            await asyncio.sleep(POLL_INTERVAL)
    except BaseException:
        if pid:
            try:
                await cancel(pid)
            except Exception:
                pass
        raise
    finally:
        sched.media.release(key)


def start_job(mid: int):
    if mid in _tasks and not _tasks[mid].done():
        return
    _tasks[mid] = asyncio.create_task(run_job(mid))


def resume_jobs():
    for m in db.unfinished_jobs():
        if m["mode"] in ("image", "video"):
            if (m["job"] or {}).get("prompt_id"):
                start_job(m["id"])
            else:
                db.update_message(m["id"], status="error", error="Прервано перезапуском сервера. Отправь ещё раз.")
        else:
            db.update_message(m["id"], status="error", error="Прервано перезапуском сервера.")

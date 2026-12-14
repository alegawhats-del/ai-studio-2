"""Справедливое распределение мощности между пользователями.

Текстовая модель обслуживает столько запросов одновременно, сколько у неё мест (ARCHITECT_PARALLEL),
видеокарта для фото и видео — одну задачу за раз. Когда желающих больше, очередь идёт не по принципу
«кто первый отправил», а по кругу между пользователями: следующим берётся тот, у кого сейчас меньше всего
работающих задач и кто дольше всех ждал. Один человек не может занять всё, отправив десять задач подряд.
"""
import asyncio
import os
import time


class FairGate:
    def __init__(self, capacity: int):
        self.capacity = max(1, capacity)
        self.running: dict[str, int] = {}          # ключ -> пользователь
        self.waiting: list[dict] = []              # {key, user, fut, t}
        self.last_grant: dict[int, float] = {}
        self.served = 0

    def _count(self, user):
        return sum(1 for u in self.running.values() if u == user)

    def _grant(self):
        while self.waiting and len(self.running) < self.capacity:
            w = min(self.waiting, key=lambda x: (self._count(x["user"]), self.last_grant.get(x["user"], 0), x["t"]))
            self.waiting.remove(w)
            if w["fut"].done():
                continue
            self.running[w["key"]] = w["user"]
            self.last_grant[w["user"]] = time.time()
            self.served += 1
            w["fut"].set_result(True)

    def enqueue(self, user: int, key) -> asyncio.Future:
        key = str(key)
        fut = asyncio.get_running_loop().create_future()
        self.waiting.append({"key": key, "user": user, "fut": fut, "t": time.time()})
        self._grant()
        return fut

    async def acquire(self, user: int, key):
        fut = self.enqueue(user, key)
        try:
            await fut
        except asyncio.CancelledError:
            self.cancel(key)
            raise

    def position(self, key):
        """Сколько задач будет обслужено раньше этой (None, если она не ждёт)."""
        key = str(key)
        me = next((w for w in self.waiting if w["key"] == key), None)
        if not me:
            return None
        order = sorted(self.waiting, key=lambda x: (self._count(x["user"]), self.last_grant.get(x["user"], 0), x["t"]))
        return order.index(me)

    def cancel(self, key):
        key = str(key)
        for w in list(self.waiting):
            if w["key"] == key:
                self.waiting.remove(w)
                if not w["fut"].done():
                    w["fut"].cancel()
        self.release(key)

    def release(self, key):
        if self.running.pop(str(key), None) is not None:
            self._grant()

    def stats(self):
        return {"capacity": self.capacity, "running": len(self.running), "waiting": len(self.waiting), "served": self.served,
                "users_waiting": len({w["user"] for w in self.waiting})}


text = FairGate(int(os.environ.get("ARCHITECT_PARALLEL") or os.environ.get("QWEN_PARALLEL", "3") or 3))
media = FairGate(int(os.environ.get("COMFY_PARALLEL", "1") or 1))
# вторая модель (Агент) — отдельный сервер со своими местами: не ждёт, пока Архитектор думает
agent = FairGate(int(os.environ.get("AGENT_PARALLEL", "") or os.environ.get("QWEN_PARALLEL", "3") or 3))


def gate(role_name: str) -> FairGate:
    """Очередь к модели роли. Если Агент — та же модель, что Архитектор, очередь общая."""
    from . import llm
    return agent if (role_name == "agent" and llm.SPLIT) else text

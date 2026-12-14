import streamlit as st
from orchestrator import process_request

st.set_page_config(page_title="XORTRON Command Center", page_icon="👁️")

st.title("👁️ XORTRON: Orchestration Mode")
st.markdown("---")

if "messages" not in st.session_state:
    st.session_state.messages = []

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

if prompt := st.chat_input("Введите цель..."):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        with st.spinner("Архитектор анализирует..."):
            response = process_request(prompt)
            st.markdown(response)
    st.session_state.messages.append({"role": "assistant", "content": response})

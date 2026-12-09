"""Gradio buyer chat (development UI). A thin client of the HTTP API.

    API_URL=http://localhost:8000 CHAT_SITE_KEY=... python -m frontdesk.ui.chat_app

The real customer-facing page is the tenant's own website calling the same API.
This page polls the outbox, so a staff approval shows up without the buyer typing.
"""

import os
import uuid

import gradio as gr

from frontdesk.ui.client import ApiError, BuyerClient
from frontdesk.ui.format import STATUS_NOTE

POLL_SECONDS = 3


def new_conv_id() -> str:
    return "web" + uuid.uuid4().hex


def _as_chat(messages: list[dict]) -> list[dict]:
    role = {"buyer": "user", "agent": "assistant", "staff": "assistant"}
    return [{"role": role.get(m["role"], "assistant"), "content": m["content"]} for m in messages]


def build_ui(client: BuyerClient, title: str = "Front desk (dev chat)") -> gr.Blocks:
    def start():
        return new_conv_id(), [], 0, "", ""

    def pull(conv, history, cursor):
        """Fetch anything new from the outbox (staff replies land here)."""
        if not conv:
            return history, cursor, ""
        try:
            page = client.messages(conv, cursor)
        except ApiError as e:
            return history, cursor, e.friendly()
        return history + _as_chat(page["messages"]), page["next_after"], ""

    def send(text, conv, history, cursor):
        text = (text or "").strip()
        if not text:
            return "", history, cursor, ""
        try:
            r = client.send(conv, text)
        except ApiError as e:
            return text, history, cursor, e.friendly()  # keep the text so nothing is lost
        history, cursor, err = pull(conv, history, cursor)
        return "", history, cursor, err or STATUS_NOTE.get(r["status"], "")

    with gr.Blocks(title=title) as ui:
        gr.Markdown(f"## {title}\nDemo data only. Don't type real card or ID numbers.")
        conv = gr.State()
        cursor = gr.State(0)
        chat = gr.Chatbot(height=460, label="Conversation")
        note = gr.Markdown()
        box = gr.Textbox(placeholder="Type a message (English or Hinglish)", show_label=False)
        with gr.Row():
            send_btn = gr.Button("Send", variant="primary")
            new_btn = gr.Button("New conversation")

        ui.load(start, None, [conv, chat, cursor, box, note])
        new_btn.click(start, None, [conv, chat, cursor, box, note])
        for trigger in (box.submit, send_btn.click):
            trigger(send, [box, conv, chat, cursor], [box, chat, cursor, note])
        gr.Timer(POLL_SECONDS).tick(pull, [conv, chat, cursor], [chat, cursor, note])
    return ui


def main() -> None:
    client = BuyerClient(
        os.environ.get("API_URL", "http://localhost:8000"),
        os.environ.get("CHAT_SITE_KEY", "dev-site-key-demo_builder"),
    )
    build_ui(client).launch(server_name="0.0.0.0", server_port=int(os.environ.get("PORT", 7860)))


if __name__ == "__main__":
    main()

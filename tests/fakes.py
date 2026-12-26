"""A BotApi stand-in that records calls and never touches the network."""

from __future__ import annotations


class RecordingApi:
    def __init__(self) -> None:
        self.messages: list[dict] = []
        self.edits: list[dict] = []
        self.answers: list[dict] = []
        self.webhooks: list[dict] = []
        self.deleted: list[dict] = []
        self.media: list[dict] = []
        self._next = 500

    def send_message(self, chat_id, text, *, keyboard=None, force_reply=False):
        self._next += 1
        self.messages.append({
            "chat_id": chat_id, "text": text, "keyboard": keyboard, "force_reply": force_reply,
        })
        return self._next

    def send_photo(self, chat_id, photo, *, caption="", keyboard=None):
        self._next += 1
        self.media.append(
            {"kind": "photo", "chat_id": chat_id, "source": photo,
             "caption": caption, "keyboard": keyboard}
        )
        return self._next

    def send_document(self, chat_id, document, *, caption="", keyboard=None):
        self._next += 1
        self.media.append(
            {"kind": "document", "chat_id": chat_id, "source": document,
             "caption": caption, "keyboard": keyboard}
        )
        return self._next

    def send_file(self, chat_id, name, data, *, caption=""):
        self._next += 1
        self.media.append({"kind": "file", "chat_id": chat_id, "source": name,
                           "data": data, "caption": caption, "prompts_before": len(self.messages)})
        return self._next

    def edit_message_text(self, chat_id, message_id, text, *, keyboard=None):
        self.edits.append({"chat_id": chat_id, "message_id": message_id, "text": text})
        return True

    def answer_callback(self, callback_id, text, alert=False):
        self.answers.append({"id": callback_id, "text": text, "alert": alert})

    def set_webhook(self, url, *, secret_token, drop_pending_updates=False, allowed_updates=()):
        self.webhooks.append({"url": url, "secret": secret_token, "drop": drop_pending_updates})
        return True

    def delete_webhook(self, *, drop_pending_updates=False):
        self.deleted.append({"drop": drop_pending_updates})
        return True

    def get_updates(self, offset=None, timeout=25, allowed_updates=()):
        return []

    def get_me(self):
        return {"id": 1, "username": "test_bot"}

    def close(self):
        pass

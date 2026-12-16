"""Create both MIME alternatives from the same saved report."""

from datetime import UTC, datetime
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime, make_msgid
from html.parser import HTMLParser

from app.reports import templates


def subject(doc):
    return f"{doc['company']} competitive analysis · {doc['date']}"


class Plain(HTMLParser):
    """Keep readable paragraphs and source URLs in the text alternative."""

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_endtag(self, tag):
        if tag in ("p", "h1", "h2", "h3", "td", "div"):
            self.parts.append("\n")

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append("\n")

    def text(self):
        return "\n".join(line.strip() for line in "".join(self.parts).splitlines() if line.strip())


def body(doc):
    return templates.get_template("email.html").render(**doc)


def compose(doc, sender, recipient):
    html = body(doc)
    plain = Plain()
    plain.feed(html)
    plain.close()
    msg = EmailMessage(policy=SMTP)
    msg["Subject"] = subject(doc)
    msg["From"] = sender
    msg["To"] = recipient
    msg["Date"] = format_datetime(datetime.now(UTC))
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[1])
    msg.set_content(plain.text())
    msg.add_alternative(html, subtype="html")
    return msg.as_bytes()

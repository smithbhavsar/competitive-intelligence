"""Google's web-server authorization flow. No email is sent here."""

import base64
import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

import httpx
from google.auth.transport.requests import Request
from google.oauth2 import id_token

CALLBACK = "http://localhost:8000/gmail/callback"
SEND = "https://www.googleapis.com/auth/gmail.send"


class GrantError(Exception):
    pass


@dataclass(frozen=True, repr=False)
class Grant:
    subject: str
    email: str
    refresh: str | None


class Google:
    def __init__(self):
        path = Path(os.environ.get("GOOGLE_CLIENT_FILE", "~/Downloads/google_credentials.json"))
        cfg = json.loads(path.expanduser().read_text())["web"]
        if CALLBACK not in cfg["redirect_uris"]:
            raise RuntimeError("Register the localhost callback for this web client.")
        self.client_id = cfg["client_id"]
        self.secret = cfg["client_secret"]

    def url(self, state, nonce, verifier):
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        query = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": CALLBACK,
                "response_type": "code",
                "scope": "openid email " + SEND,
                "state": state,
                "nonce": nonce,
                "access_type": "offline",
                "prompt": "select_account consent",
                "code_challenge": challenge.decode().rstrip("="),
                "code_challenge_method": "S256",
            }
        )
        return "https://accounts.google.com/o/oauth2/v2/auth?" + query

    def exchange(self, code, nonce, verifier):
        try:
            r = httpx.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": self.client_id,
                    "client_secret": self.secret,
                    "redirect_uri": CALLBACK,
                    "grant_type": "authorization_code",
                    "code_verifier": verifier,
                },
                timeout=15,
                follow_redirects=False,
            )
            r.raise_for_status()
            data = r.json()
            claims = id_token.verify_oauth2_token(data["id_token"], Request(), self.client_id)
            if (
                not secrets.compare_digest(claims["nonce"], nonce)
                or claims.get("email_verified") is not True
                or not claims["sub"]
                or not claims["email"]
                or not data["access_token"]
                or SEND not in data["scope"].split()
            ):
                raise GrantError
            return Grant(claims["sub"], claims["email"].lower(), data.get("refresh_token"))
        except Exception:
            # Provider errors can carry sensitive request/response content.
            raise GrantError("Google could not confirm the account and send permission.") from None

    def sender_token(self, refresh, subject, email):
        """Exchange only this connection's refresh token and verify its current identity."""
        with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
            token = client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": self.client_id,
                    "client_secret": self.secret,
                    "grant_type": "refresh_token",
                    "refresh_token": refresh,
                },
            )
            if token.status_code in (400, 401):
                raise GrantError
            token.raise_for_status()
            data = token.json()
            access = data["access_token"]
            if not access or SEND not in data.get("scope", "").split():
                raise GrantError
            user = client.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": f"Bearer {access}"},
            )
            user.raise_for_status()
            identity = user.json()
            if (
                identity.get("sub") != subject
                or identity.get("email_verified") is not True
                or identity.get("email", "").lower() != email.lower()
            ):
                raise GrantError
            return access

    def send_message(self, access, message):
        """Only a definitive rejection permits a later retry. Never retry a POST here."""
        response = httpx.post(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
            headers={"Authorization": f"Bearer {access}"},
            json={"raw": base64.urlsafe_b64encode(message).decode("ascii")},
            timeout=25,
            follow_redirects=False,
            trust_env=False,
        )
        if response.status_code in (400, 401, 403, 404, 413, 429):
            raise Rejected(response.status_code)
        response.raise_for_status()
        return response.json()["id"]


class Rejected(Exception):
    """A definitive Gmail rejection. Never forward a provider response body."""

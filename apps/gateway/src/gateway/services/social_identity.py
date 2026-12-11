"""Browser OAuth login with provider-owned profile endpoints and PKCE."""
from base64 import urlsafe_b64encode
from hashlib import sha256
from urllib.parse import urlencode

import httpx

from gateway.services.external_identity import ExternalProfile
from gateway.services.errors import GatewayError


class SocialConnector:
    supports_redirect_uri = True

    def __init__(self, secret_resolver, transport=None):
        self.secret_resolver = secret_resolver
        self.transport = transport

    def authorization_url(self, source, state, nonce, redirect_uri):
        challenge = urlsafe_b64encode(sha256(nonce.encode()).digest()).rstrip(b"=").decode()
        params = dict(client_id=source.client_id, state=state, redirect_uri=redirect_uri,
                      response_type="code", code_challenge_method="S256", code_challenge=challenge)
        if source.provider == "google":
            params["scope"] = "openid profile"
            endpoint = "https://accounts.google.com/o/oauth2/v2/auth"
        else:
            endpoint = "https://github.com/login/oauth/authorize"
        return endpoint + "?" + urlencode(params)

    async def exchange_code(self, source, code, nonce, *, redirect_uri):
        google = source.provider == "google"
        token_url = "https://oauth2.googleapis.com/token" if google else "https://github.com/login/oauth/access_token"
        profile_url = "https://openidconnect.googleapis.com/v1/userinfo" if google else "https://api.github.com/user"
        async with httpx.AsyncClient(transport=self.transport, timeout=10, headers={"Accept": "application/json"}) as client:
            response = await client.post(token_url, data={
                "grant_type": "authorization_code", "code": code, "code_verifier": nonce,
                "redirect_uri": redirect_uri, "client_id": source.client_id,
                "client_secret": await self.secret_resolver(source),
            })
            response.raise_for_status()
            token = response.json()["access_token"]
            profile = await client.get(profile_url, headers={"Authorization": f"Bearer {token}"})
            profile.raise_for_status()
            data = profile.json()
        subject = data.get("sub" if google else "id")
        if google and (not isinstance(subject, str) or not subject.strip()):
            raise ValueError("Missing Google subject")
        if not google and (type(subject) is not int or subject <= 0):
            raise ValueError("Missing GitHub user ID")
        name = data.get("name") or data.get("login") or str(subject)
        return ExternalProfile(source.provider, str(subject), name[:256], revocation_token=token)

    async def revoke(self, source, token):
        async with httpx.AsyncClient(transport=self.transport, timeout=8) as client:
            if source.provider == "google":
                response = await client.post("https://oauth2.googleapis.com/revoke", data={"token": token})
                if response.status_code == 400 and response.json().get("error") == "invalid_token":
                    raise GatewayError("reauthorize", "Sign in with this provider before unlinking")
            else:
                response = await client.request("DELETE",
                    f"https://api.github.com/applications/{source.client_id}/grant",
                    auth=(source.client_id, await self.secret_resolver(source)),
                    headers={"Accept": "application/vnd.github+json"}, json={"access_token": token})
                if response.status_code == 404:
                    raise GatewayError("reauthorize", "Sign in with this provider before unlinking")
            response.raise_for_status()

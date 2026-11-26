"""Constant-time token authentication for the two P3 roles."""
import hmac


class Identity:
    def __init__(self, role="anonymous", token=""):
        self.role = role
        self.token = token

    @property
    def who(self):
        return self.role if self.role != "anonymous" else "anonymous"


class AuthService:
    def __init__(self, config):
        auth = config.get("auth", {})
        self.enabled = bool(auth.get("enabled", False))
        tokens = auth.get("tokens", {})
        self._tokens = []
        if self.enabled:
            if not isinstance(tokens, dict):
                raise ValueError("auth.tokens must be an object")
            for token, role in tokens.items():
                if not isinstance(token, str) or not token:
                    raise ValueError("auth token must be a non-empty string")
                if role not in ("admin", "guest"):
                    raise ValueError("auth token role must be admin or guest")
                self._tokens.append((token, role))

    def identify(self, token):
        if not self.enabled:
            return Identity("anonymous")
        if not isinstance(token, str) or not token:
            return Identity()
        matched_role = None
        for candidate, role in self._tokens:
            if hmac.compare_digest(token, candidate):
                matched_role = role
        return Identity(matched_role, token) if matched_role else Identity()

    def authorize(self, identity, method):
        if not self.enabled or identity.role == "admin":
            return True
        return identity.role == "guest" and method in ("GET", "HEAD", "OPTIONS")

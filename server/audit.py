"""Audit writes shared by HTTP, login and command paths."""


class AuditService:
    def __init__(self, db):
        self.db = db

    def record(self, request, action, detail=None, who=None):
        identity = getattr(request.state, "identity", None)
        actor = who or getattr(identity, "who", "system")
        return self.db.insert_audit(actor, action, detail)

"""Pseudonymized export of the training data: features + confirmed labels.

The patient id is replaced by HMAC-SHA256(EXPORT_HMAC_KEY, patient id): records of the same patient stay
linkable inside an export (and across exports with the same key), but the id cannot be recovered without the
key. No identifying data, no dates, no doctor ids, no assessment ids. Same layout as dataset/data.csv
(ID, 450 features, class), so it can be fed to the training pipeline.
"""

import csv
import hashlib
import hmac
import io

from sqlalchemy import select

from app.config import Settings
from app.db.engine import Databases
from app.db.models_patients import Assessment
from app.ml.features import FeatureSchema
from app.services.audit import AuditLog
from app.services.auth import Principal
from app.services.context import RequestContext


class ExportConfigError(RuntimeError):
    pass


class ExportService:
    def __init__(self, settings: Settings, databases: Databases, schema: FeatureSchema, audit: AuditLog):
        if settings.export_hmac_key is None:
            raise ExportConfigError("EXPORT_HMAC_KEY is not configured")
        self._key = settings.export_hmac_key.get_secret_value().encode()
        self.patients = databases.sessions["patients"]
        self.schema = schema
        self.audit = audit

    def pseudonym(self, patient_id) -> str:
        return hmac.new(self._key, patient_id.bytes, hashlib.sha256).hexdigest()

    async def training_data_csv(self, ctx: RequestContext, p: Principal) -> tuple[str, int]:
        async with self.patients() as session:
            rows = (await session.execute(
                select(Assessment.patient_id, Assessment.features, Assessment.confirmed_class)
                .where(Assessment.confirmed_class.is_not(None),
                       Assessment.feature_schema_version == self.schema.version)
                .order_by(Assessment.patient_id, Assessment.created_at))).all()
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(["ID", *self.schema.columns, "class"])
        for patient_id, features, label in rows:
            writer.writerow([self.pseudonym(patient_id), *(repr(float(v)) for v in features), label])
        await self.audit.record(ctx, "admin.training_data.export", "success", actor_id=p.account_id,
                                actor_role=p.role, details={"records": len(rows)})
        return out.getvalue(), len(rows)

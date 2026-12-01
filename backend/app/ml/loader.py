"""Load the active model from the configuration (MODEL_VERSION + MODEL_SHA256 + MODEL_STORE_DIR)."""

from app.config import Settings
from app.ml.features import feature_schema
from app.ml.model import LoadedModel, ModelLoadError, artifact_path, load_model


def load_active_model(settings: Settings) -> LoadedModel:
    if not settings.model_version or not settings.model_sha256:
        raise ModelLoadError("MODEL_VERSION and MODEL_SHA256 must be configured (see scripts/register_model.py)")
    model = load_model(artifact_path(settings.model_store_dir, settings.model_version), settings.model_sha256,
                       settings.model_version)
    return model.bind_schema(list(feature_schema().columns))

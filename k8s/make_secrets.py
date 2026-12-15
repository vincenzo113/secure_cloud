"""Prints the Kubernetes Secrets as JSON, from the files in secrets/ (the same used by Compose).

Run by scripts/k8s-up.ps1 inside the api image, with secrets/ mounted on /secrets, and piped to "kubectl apply -f -":
no value is written to the repository, passed on a command line or shown on the terminal.

Missing values are generated and saved in secrets/ (existing ones are never changed). Every workload gets a Secret
with only the values it needs.
"""

import base64
import datetime
import json
import secrets
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

DIR = Path("/secrets")
HOST = "secure-cloud.localhost"
APP = "secure-cloud"
INGRESS = "nginx-ingress"
ROLES = ["MIGRATOR_PASSWORD", "CRED_APP_PASSWORD", "PATIENTS_APP_PASSWORD", "LOG_APP_PASSWORD", "RETRAIN_JOB_PASSWORD"]
API = ["CRED_APP_PASSWORD", "PATIENTS_APP_PASSWORD", "LOG_APP_PASSWORD", "JWT_SECRET", "PII_ENCRYPTION_KEYS",
       "PII_ACTIVE_KEY_ID"]
API_OPTIONAL = ["JWT_KEY_ID", "JWT_PREVIOUS_SECRETS"]      # present only during a key rotation


def load_env() -> dict[str, str]:
    path = DIR / "backend.env"
    text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    env = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.split(" #", 1)[0].strip()

    generated = {key: secrets.token_urlsafe(32) for key in ROLES if not env.get(key)}
    if not env.get("JWT_SECRET"):
        generated["JWT_SECRET"] = secrets.token_urlsafe(48)
    if not env.get("PII_ENCRYPTION_KEYS"):
        generated["PII_ENCRYPTION_KEYS"] = "p1:" + base64.b64encode(secrets.token_bytes(32)).decode()
        generated["PII_ACTIVE_KEY_ID"] = "p1"
    if generated:
        empty = [line for line in text.splitlines() if line.split("=", 1)[0].strip() not in generated]
        path.write_text("\n".join([*empty, *(f"{k}={v}" for k, v in generated.items())]) + "\n", encoding="utf-8")
        print(f"secrets/backend.env: generated {', '.join(generated)}", file=sys.stderr)
    return {**env, **generated}


def load_superuser() -> str:
    path = DIR / "pg_superuser.txt"
    if not path.exists():
        path.write_text(secrets.token_hex(32), encoding="ascii")
        print("secrets/pg_superuser.txt: generated", file=sys.stderr)
    return path.read_text(encoding="utf-8-sig").strip()


def load_certificate() -> tuple[str, str]:
    """Self-signed certificate of the local cluster. With a real domain: put the files of a CA here."""
    crt, key = DIR / "tls.crt", DIR / "tls.key"
    if not (crt.exists() and key.exists()):
        private = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
        now = datetime.datetime.now(datetime.UTC)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(private.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(hours=1))
                .not_valid_after(now + datetime.timedelta(days=365))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .sign(private, hashes.SHA256()))
        key.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
        crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        print("secrets/tls.crt, secrets/tls.key: generated (self-signed)", file=sys.stderr)
    return crt.read_text(), key.read_text()


def secret(namespace: str, name: str, values: dict[str, str], kind: str = "Opaque") -> dict:
    return {"apiVersion": "v1", "kind": "Secret", "type": kind, "metadata": {"name": name, "namespace": namespace},
            "data": {k: base64.b64encode(v.encode()).decode() for k, v in values.items()}}


def main() -> None:
    env, superuser = load_env(), load_superuser()
    crt, key = load_certificate()
    items = [
        secret(APP, "postgres-superuser", {"password": superuser}),                       # db, bootstrap
        secret(APP, "db-roles", {"roles.env": "".join(f"{k}={env[k]}\n" for k in ROLES)}),  # bootstrap
        secret(APP, "migrator-secrets", {"MIGRATOR_PASSWORD": env["MIGRATOR_PASSWORD"]}),  # migrations, backup, cleanup
        secret(APP, "api-secrets", {**{k: env[k] for k in API}, **{k: env[k] for k in API_OPTIONAL if env.get(k)}}),
        secret(APP, "retrain-secrets", {k: env[k] for k in ("RETRAIN_JOB_PASSWORD", "LOG_APP_PASSWORD")}),
        secret(INGRESS, "secure-cloud-tls", {"tls.crt": crt, "tls.key": key}, "kubernetes.io/tls"),
    ]
    print(json.dumps({"apiVersion": "v1", "kind": "List", "items": items}))


if __name__ == "__main__":
    main()

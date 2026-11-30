import json
import os
import re
import sys


def _get_env(name, default=""):
    value = os.getenv(name)
    if value is None:
        value = default
    return value.strip() if isinstance(value, str) else value


variables = [
    'DOCUMENTOS_CRUD_URL',
    'GESTOR_DOCUMENTAL_URL',
    'VERIFICACION',
    'VERIFICACION_EXTERNA',
    'QR_SECRET_PROVIDER',
]

env = _get_env("RUN_MODE", "dev").lower()
API_PORT = _get_env("API_PORT", "8080")
DOCUMENTOS_CRUD_URL = _get_env("DOCUMENTOS_CRUD_URL")
GESTOR_DOCUMENTAL_URL = _get_env("GESTOR_DOCUMENTAL_URL")
VERIFICACION = _get_env("VERIFICACION")
VERIFICACION_EXTERNA = _get_env("VERIFICACION_EXTERNA")
QR_SIGNING_SECRET = _get_env("QR_SIGNING_SECRET")
QR_SECRET_PROVIDER = _get_env("QR_SECRET_PROVIDER")
QR_SECRET_NAME = _get_env("QR_SECRET_NAME")
QR_SECRET_ACTIVE_VERSION = _get_env("QR_SECRET_ACTIVE_VERSION")
QR_SECRET_VERSIONS_JSON = _get_env("QR_SECRET_VERSIONS_JSON")
CORS_ORIGINS = _get_env("CORS_ORIGINS")
AWS_REGION = _get_env("AWS_REGION", "us-east-1")
AWS_ENDPOINT_URL = _get_env("AWS_ENDPOINT_URL")
AWS_ACCESS_KEY_ID = _get_env("AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = _get_env("AWS_SECRET_ACCESS_KEY")
DIPLOMAS_DYNAMODB_FIRMA_TABLE = _get_env("DIPLOMAS_DYNAMODB_FIRMA_TABLE")
DIPLOMAS_MID_URL = _get_env("DIPLOMAS_MID_URL")
ESCANEAR_ARCHIVO_URL = _get_env("ESCANEAR_ARCHIVO_URL")
ENV = env

if env == "dev":
    origins = ["*"]
else:
    origins = [
        re.compile(r"^https?://([a-zA-Z0-9-]+\.)*udistrital\.edu\.co(?::\d+)?$"),
    ]

if CORS_ORIGINS:
    explicit_origins = [origin.strip() for origin in CORS_ORIGINS.split(",") if origin.strip()]
    if explicit_origins:
        origins = explicit_origins

api_cors_config = {
    "origins": origins,
    "methods": ["OPTIONS", "GET", "POST"],
    "allow_headers": ["Authorization", "Content-Type", "Origin", "Accept"],
    "expose_headers": ["Content-Disposition", "Content-Type", "Cache-Control"],
    "supports_credentials": True,
    "automatic_options": True,
    "vary_header": True,
}

def checkEnv():
    for variable in variables:
        if variable not in os.environ:
            print(f"{variable} environment variable not found")
            sys.exit()

    if "QR_SECRET_NAME" not in os.environ:
        print("QR_SECRET_NAME environment variable not found")
        sys.exit()


def get_api_port():
    return _get_env("API_PORT", "8080")


def get_documentos_crud_url():
    return _get_env("DOCUMENTOS_CRUD_URL")


def get_gestor_documental_url():
    return _get_env("GESTOR_DOCUMENTAL_URL")


def get_verificacion_url():
    return _get_env("VERIFICACION")


def get_verificacion_externa_url():
    return _get_env("VERIFICACION_EXTERNA")


def get_qr_base_url():
    return get_verificacion_externa_url()


def get_qr_signing_secret():
    return _get_env("QR_SIGNING_SECRET")


def get_qr_secret_provider():
    return _get_env("QR_SECRET_PROVIDER").lower()


def get_qr_secret_name():
    return _get_env("QR_SECRET_NAME")


def get_qr_secret_active_version():
    return _get_env("QR_SECRET_ACTIVE_VERSION")


def get_qr_secret_versions():
    raw = _get_env("QR_SECRET_VERSIONS_JSON")
    if not raw:
        return {}
    return json.loads(raw)


def get_aws_region():
    return _get_env("AWS_REGION", "us-east-1")


def get_aws_endpoint_url():
    return _get_env("AWS_ENDPOINT_URL")


def get_aws_access_key_id():
    return _get_env("AWS_ACCESS_KEY_ID")


def get_aws_secret_access_key():
    return _get_env("AWS_SECRET_ACCESS_KEY")


def get_diplomas_dynamodb_firma_table():
    table_name = _get_env("DIPLOMAS_DYNAMODB_FIRMA_TABLE")
    if not table_name:
        raise RuntimeError(
            "DIPLOMAS_DYNAMODB_FIRMA_TABLE is required for diplomas DynamoDB operations"
        )
    return table_name


def get_diplomas_mid_url():
    return _get_env("DIPLOMAS_MID_URL").rstrip("/")


def get_escanear_archivo_url():
    return _get_env("ESCANEAR_ARCHIVO_URL").rstrip("/")

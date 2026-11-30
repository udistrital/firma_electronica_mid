import base64
import hashlib
import json
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

from conf.conf import (
    get_aws_access_key_id,
    get_aws_endpoint_url,
    get_aws_region,
    get_aws_secret_access_key,
    get_diplomas_dynamodb_firma_table,
)


def _aws_client(service_name):
    kwargs = {
        "region_name": get_aws_region(),
    }
    endpoint_url = get_aws_endpoint_url()
    access_key = get_aws_access_key_id()
    secret_key = get_aws_secret_access_key()

    if endpoint_url:
        kwargs["endpoint_url"] = endpoint_url
    if access_key and secret_key:
        kwargs["aws_access_key_id"] = access_key
        kwargs["aws_secret_access_key"] = secret_key

    return boto3.client(service_name, **kwargs)


def build_document_sk(repositorio_documental, documento_id):
    repositorio = str(repositorio_documental).strip().lower()
    return f"repositorio_documental#{repositorio}#documento_id#{documento_id}"


def calculate_base64_sha256(base64_pdf):
    pdf_bytes = base64.b64decode(base64_pdf)
    return hashlib.sha256(pdf_bytes).hexdigest()


def put_firma_metadata(item):
    table_name = get_diplomas_dynamodb_firma_table()
    if item["firma_id"] != item["uuid_documento"]:
        raise ValueError("firma_id must match uuid_documento for diplomas metadata")
    repositorio_documental = item["repositorio_documental"]
    sk = build_document_sk(repositorio_documental, item["documento_id"])
    dynamodb_item = {
        "PK": {"S": str(item["uuid_documento"])},
        "SK": {"S": sk},
        "firma_id": {"S": item["firma_id"]},
        "sk": {"S": sk},
        "repositorio_documental": {"S": repositorio_documental},
        "documento_id": {"S": str(item["documento_id"])},
        "codigo_autenticidad": {"S": item["codigo_autenticidad"]},
        "llaves": {"S": item["llaves"]},
        "firmantes": {"S": item["firmantes"]},
        "firma_encriptada": {"S": item["firma_encriptada"]},
        "activo": {"BOOL": item.get("activo", True)},
        "fecha_creacion": {"S": item["fecha_creacion"]},
        "uuid_documento": {"S": item["uuid_documento"]},
        "hash_sha256": {"S": item.get("hash_sha256", "")},
        "qr_url_segura": {"S": item.get("qr_url_segura") or ""},
    }
    for field in ('nombre_estudiante', 'titulo_otorgado'):
        value = item.get(field)
        if isinstance(value, str) and value.strip():
            dynamodb_item[field] = {"S": value.strip()}
    if item.get("pdfa"):
        dynamodb_item["pdfa"] = {"S": json.dumps(item["pdfa"])}

    try:
        _aws_client("dynamodb").put_item(
            TableName=table_name,
            Item=dynamodb_item,
            ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise ValueError("firma_electronica already exists for firma_id and sk") from exc
        raise

    return {
        "table": table_name,
        "firma_id": item["firma_id"],
        "sk": sk,
        "repositorio_documental": repositorio_documental,
        "documento_id": item["documento_id"],
    }


def _from_dynamodb_value(value):
    if "S" in value:
        return value["S"]
    if "N" in value:
        number = value["N"]
        return int(number) if number.isdigit() else float(number)
    if "BOOL" in value:
        return value["BOOL"]
    if "NULL" in value:
        return None
    if "M" in value:
        return {key: _from_dynamodb_value(child) for key, child in value["M"].items()}
    if "L" in value:
        return [_from_dynamodb_value(child) for child in value["L"]]
    return value


def get_firma_metadata(firma_id, sk=None):
    table_name = get_diplomas_dynamodb_firma_table()
    if sk:
        response = _aws_client("dynamodb").get_item(
            TableName=table_name,
            Key={
                "PK": {"S": str(firma_id)},
                "SK": {"S": str(sk)},
            },
            ConsistentRead=True,
        )
        item = response.get("Item")
        if not item:
            return None
        return {key: _from_dynamodb_value(value) for key, value in item.items() if key not in ("PK", "SK")}

    response = _aws_client("dynamodb").query(
        TableName=table_name,
        KeyConditionExpression="PK = :firma_id",
        ExpressionAttributeValues={":firma_id": {"S": str(firma_id)}},
        ConsistentRead=True,
        Limit=1,
    )
    items = response.get("Items", [])
    if not items:
        return None
    return {key: _from_dynamodb_value(value) for key, value in items[0].items() if key not in ("PK", "SK")}


def utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def get_firmas_metadata_por_uuid(document_uuids):
    """Consulta interna por lotes; retorna el enlace QR original sin crear tokens."""
    from uuid import UUID

    if not isinstance(document_uuids, list) or not document_uuids or len(document_uuids) > 100:
        raise ValueError("se requieren entre 1 y 100 UUID de documento")
    try:
        wanted = list(dict.fromkeys(str(UUID(value)) for value in document_uuids))
    except (ValueError, TypeError, AttributeError):
        raise ValueError("UUID de documento inválido") from None
    fields = ("firma_id", "documento_id", "uuid_documento", "repositorio_documental",
              "qr_url_segura", "codigo_autenticidad", "hash_sha256", "activo")
    names = {f"#f{i}": field for i, field in enumerate(fields)}
    aliases = {field: alias for alias, field in names.items()}
    table_name = get_diplomas_dynamodb_firma_table()
    client = _aws_client("dynamodb")
    found = {}
    for identifier in wanted:
        params = {
            "TableName": table_name,
            "KeyConditionExpression": "PK = :uuid_documento",
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": {
                ":uuid_documento": {"S": identifier},
                ":repo": {"S": "diplomas"},
                ":activo": {"BOOL": True},
            },
            "FilterExpression": (f"{aliases['repositorio_documental']} = :repo AND "
                                 f"{aliases['activo']} = :activo"),
            "ProjectionExpression": ", ".join(names),
            "ConsistentRead": True,
        }
        while True:
            page = client.query(**params)
            for raw in page.get("Items", []):
                item = {key: _from_dynamodb_value(value) for key, value in raw.items() if key in fields}
                if item.get("uuid_documento") != identifier or item.get("repositorio_documental") != "diplomas" or item.get("activo") is not True:
                    continue
                if identifier in found:
                    raise ValueError("múltiples firmas activas para un UUID de documento")
                item["documento_id"] = int(item["documento_id"])
                found[identifier] = item
            key = page.get("LastEvaluatedKey")
            if not key:
                break
            params["ExclusiveStartKey"] = key
    return [found[value] for value in wanted if value in found]

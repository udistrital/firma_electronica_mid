import base64
import hashlib
import json
import logging
import os
import uuid

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from flask import Response, request

from conf.conf import (
    get_documentos_crud_url,
    get_gestor_documental_url,
    get_qr_base_url,
)
from models.firma import firmar
from models.firma_electronica import ElectronicSign
from services.document_store import (
    calculate_base64_sha256,
    get_firma_metadata,
    put_firma_metadata,
    utc_now_iso,
)
from services.pdfa import finalize_pdfa
from services.qr_security import build_qr_url, validate_qr_token


def _get_qr_id(data):
    if not isinstance(data, dict):
        raise ValueError("Invalid request body")

    token = data.get("id_verificacion")
    if not isinstance(token, str) or not token.strip():
        raise ValueError("Field id_verificacion is required")

    return token.strip()


def _normalize_representantes(data):
    if not isinstance(data, list):
        raise ValueError("400: invalid request body")

    for item in data:
        representantes = item["representantes"]
        if isinstance(representantes, list):
            continue
        if isinstance(representantes, dict):
            if len(representantes) == 0:
                item["representantes"] = []
                continue
            if any(key in representantes for key in ("nombre", "cargo", "tipoId", "identificacion")):
                item["representantes"] = [representantes]
                continue
        raise ValueError("400: invalid representantes field")



def _validate_firmantes(data):
    if not isinstance(data, list):
        raise ValueError("400: invalid request body")

    for item in data:
        firmantes = item["firmantes"]
        if not isinstance(firmantes, list):
            raise ValueError("400: invalid firmantes field")

        for firmante in firmantes:
            if not isinstance(firmante, dict):
                raise ValueError("400: invalid firmantes field")
            if str(firmante.get("nombre", "")).strip() == "":
                raise ValueError("400: firmante nombre is required")


def _sanitize_people_for_storage(people):
    if not isinstance(people, list):
        return people

    sanitized_people = []
    for person in people:
        if not isinstance(person, dict):
            sanitized_people.append(person)
            continue
        sanitized_person = dict(person)
        sanitized_person.pop("orden_campos", None)
        sanitized_people.append(sanitized_person)
    return sanitized_people


def _build_storage_signature_payload(firmantes, representantes):
    return {
        "firmantes": _sanitize_people_for_storage(firmantes),
        "representantes": _sanitize_people_for_storage(representantes),
    }
def _normalize_upload_field(value, preferred_keys=None):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="ignore")
    if isinstance(value, (list, tuple)):
        for item in value:
            normalized_item = _normalize_upload_field(item, preferred_keys)
            if normalized_item != "":
                return normalized_item
        return ""
    if isinstance(value, dict):
        if len(value) == 0:
            return ""
        for key in preferred_keys or []:
            if key in value:
                normalized_item = _normalize_upload_field(value[key], preferred_keys)
                if normalized_item != "":
                    return normalized_item
        if len(value) == 1:
            return _normalize_upload_field(next(iter(value.values())), preferred_keys)
        return ""
    return str(value)


def _normalize_verify_upload_fields(item):
    item["fileUp"] = _normalize_upload_field(
        item.get("fileUp", ""),
        ("fileUp", "file", "base64", "base64File", "documento", "archivo")
    )
    item["urlFileUp"] = _normalize_upload_field(
        item.get("urlFileUp", ""),
        ("urlFileUp", "url", "href", "link", "enlace")
    )


def _decode_json_response(response, service_name):
    content = response.content.decode("utf-8", errors="replace")
    preview = content.strip().replace("\n", " ")[:200]
    if response.status_code != 200:
        raise ValueError(f"{service_name} responded with status {response.status_code}: {preview}")
    if preview == "":
        raise ValueError(f"{service_name} returned an empty response")
    try:
        return json.loads(content.replace("'", '"'))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{service_name} returned invalid JSON: {preview}") from exc



def postFirmaElectronica(data):
    """
        Carga 1 documento (orientado a pdf) a Nuxeo pasando body json con archivo en base64
        y parametros como firmantes y representantes para estampado de firma electrónica en documento pdf

        Parameters
        ----------
        body : json
            json con parametros como tipoDocumento, nombre, descripcion, metadatos, base64, firmantes y representantes
        nuxeo : Nuxeo
            cliente nuxeo

        Return
        ----------
        json : info documento
    """
    response_array=[]
    archivos_temporales = []

    try:
        _normalize_representantes(data)
        _validate_firmantes(data)
        for i in range(len(data)):

            nombreGenerado = uuid.uuid4()
            archivoAFirmar = f"./documents/{nombreGenerado}ToSign.pdf"
            archivoFirma = f"./documents/{nombreGenerado}signature.pdf"
            archivoFirmado = f"./documents/{nombreGenerado}Signed.pdf"
            archivos_temporales.extend([
                archivoAFirmar,
                archivoFirma,
                archivoFirmado
            ])

            if len(str(data[i]['file'])) < 1000:
                error_dict = {
                    'Status':'invalid pdf file',
                    'Code':'400'
                }
                return Response(json.dumps(error_dict), status=400, mimetype='application/json')
            IdDocumento = data[i]['IdTipoDocumento']
            res = requests.get(get_documentos_crud_url()+'tipo_documento/'+str(IdDocumento))

            if res.status_code != 200:
                return Response(json.dumps({'Status':'404','Error': str("the id "+str(data[i]['IdTipoDocumento'])+" does not exist in documents_crud")}), status=404, mimetype='application/json')
            #Verificar que el base64 sea un pdf
            if not ElectronicSign.verificaEsPdf(data[i]['file']):
                error_dict = {
                    'Status':'El archivo no es un pdf',
                    'Code':'400'
                }
                return Response(json.dumps(error_dict), status=400, mimetype='application/json')
            #Fin verificar que el base 64 sea un pdf
            res_json = json.loads(res.content.decode('utf8').replace("'", '"'))
            blob = base64.b64decode(data[i]['file'])
            with open(os.path.expanduser(archivoAFirmar), 'wb') as fout:
                fout.write(blob)
            jsonFirmantes = _build_storage_signature_payload(
                data[i]["firmantes"],
                data[i]["representantes"],
            )
            all_metadata = json.dumps(data[i]["metadatos"])
            DicPostDoc = {
                'Metadatos': all_metadata,
                'Nombre': data[i]['nombre'],
                "Descripcion": data[i]['descripcion'],
                'TipoDocumento':  res_json,
                'Activo': True
            }
            resPost = requests.post(get_documentos_crud_url()+'documento', json=DicPostDoc).content
            responsePostDoc = json.loads(resPost.decode("utf8"))
            electronicSign = ElectronicSign()
            objFirmaElectronica = {
                "Activo": True,
                "CodigoAutenticidad": '',
                "FirmaEncriptada": '',
                "Firmantes": json.dumps(jsonFirmantes),
                "Llaves": json.dumps({}),
                "DocumentoId": {"Id": responsePostDoc["Id"]},
            }

            reqPostFirma = requests.post(get_documentos_crud_url()+'firma_electronica', json=objFirmaElectronica).content
            responsePostFirma = json.loads(reqPostFirma.decode('utf8').replace("'", '"'))
            qr_url = build_qr_url(responsePostFirma["Id"], responsePostDoc["Id"])
            datos = {
                "firma": responsePostFirma["Id"],
                "firmantes": data[i]["firmantes"],
                "representantes": data[i]["representantes"],
                "tipo_documento": res_json["Nombre"],
                "tipo_firma": 3,
                "qr_url": qr_url,
            }
            electronicSign.estamparFirmaElectronica(datos, archivoAFirmar, archivoFirma, archivoFirmado)
            firma_electronica = firmar(str(electronicSign.docFirmadoBase64(archivoFirmado)))
            #Inicio update firma
            objFirmaElectronica = {
                "Activo": True,
                "CodigoAutenticidad": firma_electronica["codigo_autenticidad"],
                "FirmaEncriptada": firma_electronica["llaves"]["firma"],
                "Firmantes": json.dumps(jsonFirmantes),
                "Llaves": json.dumps(firma_electronica["llaves"]),
                "DocumentoId": {"Id": responsePostDoc["Id"]},
            }
            reqFirma = requests.put(get_documentos_crud_url()+ 'firma_electronica/' + responsePostFirma["Id"], json=objFirmaElectronica)
            if reqFirma.status_code != 200:
                return Response(json.dumps({'Status':'404','Error': str("the id "+str(responsePostFirma["Id"])+" does not exist in documents_crud")}), status=404, mimetype='application/json')
            #fin update firma

            #Inicio modificación metadatos de firma
            firma_electronica.pop("llaves")
            if qr_url:
                firma_electronica["qr_url_segura"] = qr_url
            #Fin modificación
            all_metadata = json.dumps({**firma_electronica, **data[i]["metadatos"], **jsonFirmantes})
            docFirmadoBase64 = str(electronicSign.docFirmadoBase64(archivoFirmado))
            putUpdateJson = [{
                "IdTipoDocumento": data[i]['IdTipoDocumento'],
                "nombre": data[i]['nombre'],
                "metadatos": all_metadata,
                "descripcion": data[i]['descripcion'],
                "file": docFirmadoBase64,
                "idDocumento": responsePostDoc["Id"]
            }]
            reqPutFirma = requests.put(get_gestor_documental_url()+'document/putUpdate', json=putUpdateJson).content
            responsePutUpdate = json.loads(reqPutFirma.decode("utf8"))
            response_array.append(responsePutUpdate)
        responsePutUpdate = response_array if len(response_array) > 1 else responsePutUpdate
        responsePutUpdate['file'] = docFirmadoBase64
        return Response(json.dumps(responsePutUpdate), status=200, mimetype='application/json')
    except Exception as e:
        logging.error("type error: " + str(e))

        if str(e) == "'IdTipoDocumento'":
            error_dict = {'Status':'the field IdTipoDocumento is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'nombre'":
            error_dict = {'Status':'the field nombre is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'file'":
            error_dict = {'Status':'the field file is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'metadatos'":
            error_dict = {'Status':'the field metadatos is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'descripcion'":
            error_dict = {'Status':'the field descripcion is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'representantes'":
            error_dict = {'Status':'the field representantes is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'firmantes'":
            error_dict = {'Status':'the field firmantes is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif 'firmante nombre is required' in str(e):
            error_dict = {'Status':'the field firmantes.nombre is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif '400' in str(e):
            DicStatus = {'Status':'invalid request body', 'Code':'400'}
            return Response(json.dumps(DicStatus), status=400, mimetype='application/json')
        return Response(json.dumps({'Status':'500','Error':str(e)}), status=500, mimetype='application/json')
    finally:
        for f in archivos_temporales:
            try:
                if os.path.exists(f):
                    os.remove(f)
            except Exception:
                pass


def _get_storage_destination(item):
    destino = (
        item.get("repositorio_documental")
        or item.get("gestor_documental")
        or item.get("destino_almacenamiento")
        or item.get("repositorio_destino")
        or "nuxeo"
    )
    return str(destino).strip().lower()


def _get_documento_id(item):
    documento_id = item.get("documento_id") or item.get("DocumentoId") or item.get("idDocumento")
    if isinstance(documento_id, dict):
        documento_id = documento_id.get("Id") or documento_id.get("id")
    if documento_id is None and isinstance(item.get("metadatos"), dict):
        documento_id = item["metadatos"].get("documento_id")
    if documento_id is None:
        raise ValueError("400: documento_id is required for repositorio_documental diplomas")
    return int(documento_id)


def _build_error_response(error):
    if str(error) == "'IdTipoDocumento'":
        return Response(json.dumps({'Status':'the field IdTipoDocumento is required','Code':'400'}), status=400, mimetype='application/json')
    if str(error) == "'nombre'":
        return Response(json.dumps({'Status':'the field nombre is required','Code':'400'}), status=400, mimetype='application/json')
    if str(error) == "'file'":
        return Response(json.dumps({'Status':'the field file is required','Code':'400'}), status=400, mimetype='application/json')
    if str(error) == "'metadatos'":
        return Response(json.dumps({'Status':'the field metadatos is required','Code':'400'}), status=400, mimetype='application/json')
    if str(error) == "'descripcion'":
        return Response(json.dumps({'Status':'the field descripcion is required','Code':'400'}), status=400, mimetype='application/json')
    if str(error) == "'representantes'":
        return Response(json.dumps({'Status':'the field representantes is required','Code':'400'}), status=400, mimetype='application/json')
    if str(error) == "'firmantes'":
        return Response(json.dumps({'Status':'the field firmantes is required','Code':'400'}), status=400, mimetype='application/json')
    if 'firmante nombre is required' in str(error):
        return Response(json.dumps({'Status':'the field firmantes.nombre is required','Code':'400'}), status=400, mimetype='application/json')
    if '400' in str(error):
        return Response(json.dumps({'Status':'invalid request body', 'Code':'400'}), status=400, mimetype='application/json')
    if 'already exists' in str(error):
        return Response(json.dumps({'Status':'409','Error':str(error)}), status=409, mimetype='application/json')
    return Response(json.dumps({'Status':'500','Error':str(error)}), status=500, mimetype='application/json')


def postFirmaElectronicaV2(data):
    response_array = []
    archivos_temporales = []

    try:
        _normalize_representantes(data)
        _validate_firmantes(data)

        for item in data:
            destino = _get_storage_destination(item)
            if destino in ("nuxeo", "gestor_documental", "gestor_documental_mid"):
                legacy_response = postFirmaElectronica([item])
                return legacy_response
            if destino not in ("s3_diplomas", "s3", "diplomas"):
                raise ValueError("400: unsupported repositorio_documental")
            repositorio_documental = "diplomas"

            nombreGenerado = uuid.uuid4()
            uuid_documento = str(uuid.uuid4())
            # Una identidad para el PDF, la firma y su partición de metadata.
            firma_id = uuid_documento
            documento_id = _get_documento_id(item)
            archivoAFirmar = f"./documents/{nombreGenerado}ToSign.pdf"
            archivoFirma = f"./documents/{nombreGenerado}signature.pdf"
            archivoFirmado = f"./documents/{nombreGenerado}Signed.pdf"
            archivos_temporales.extend([archivoAFirmar, archivoFirma, archivoFirmado])

            if len(str(item['file'])) < 1000:
                return Response(json.dumps({'Status':'invalid pdf file','Code':'400'}), status=400, mimetype='application/json')
            if not ElectronicSign.verificaEsPdf(item['file']):
                return Response(json.dumps({'Status':'El archivo no es un pdf','Code':'400'}), status=400, mimetype='application/json')

            blob = base64.b64decode(item['file'])
            with open(os.path.expanduser(archivoAFirmar), 'wb') as fout:
                fout.write(blob)

            electronicSign = ElectronicSign()
            qr_url = build_qr_url(
                firma_id,
                documento_id,
                {
                    "firma_id": firma_id,
                    "uuid_documento": uuid_documento,
                    "repositorio_documental": repositorio_documental,
                }
            )
            if not qr_url:
                return Response(json.dumps({'Status':'QR configuration is required for repositorio_documental diplomas','Code':'500'}), status=500, mimetype='application/json')

            datos = {
                "firma": firma_id,
                "firma_id": firma_id,
                "uuid_documento": uuid_documento,
                "firmantes": item["firmantes"],
                "representantes": item["representantes"],
                "tipo_firma": 3,
                "qr_url": qr_url,
                "solo_qr": True,
            }
            electronicSign.estamparFirmaElectronica(datos, archivoAFirmar, archivoFirma, archivoFirmado)
            # Last visual change precedes PDF/A validation, RSA and SHA-256.
            final_pdf, _pdfa_report = finalize_pdfa(archivoFirmado)
            docFirmadoBase64 = base64.b64encode(final_pdf).decode("ascii")
            firma_electronica = firmar(docFirmadoBase64)
            hash_sha256 = calculate_base64_sha256(docFirmadoBase64)
            jsonFirmantes = _build_storage_signature_payload(item["firmantes"], item["representantes"])
            now = utc_now_iso()
            dynamo_item = {
                "firma_id": firma_id,
                "documento_id": documento_id,
                "repositorio_documental": repositorio_documental,
                "codigo_autenticidad": firma_electronica["codigo_autenticidad"],
                "llaves": json.dumps(firma_electronica["llaves"]),
                "firmantes": json.dumps(jsonFirmantes),
                "firma_encriptada": firma_electronica["llaves"]["firma"],
                "activo": True,
                "fecha_creacion": now,
                "uuid_documento": uuid_documento,
                "hash_sha256": hash_sha256,
                "qr_url_segura": qr_url,
                "pdfa": {
                    "flavour": "2b",
                    "validator": "veraPDF",
                    "report_sha256": hashlib.sha256(_pdfa_report).hexdigest(),
                },
            }
            public_metadata = item.get("metadatos") or {}
            if isinstance(public_metadata, dict):
                for field in ("nombre_estudiante", "titulo_otorgado"):
                    value = public_metadata.get(field)
                    if isinstance(value, str) and value.strip():
                        dynamo_item[field] = value.strip()
            dynamo_ref = put_firma_metadata(dynamo_item)

            response_array.append({
                "Status": "200",
                "firma_id": firma_id,
                "repositorio_documental": repositorio_documental,
                "documento_id": documento_id,
                "uuid_documento": uuid_documento,
                "hash_sha256": hash_sha256,
                "codigo_autenticidad": firma_electronica["codigo_autenticidad"],
                "firma_encriptada": firma_electronica["llaves"]["firma"],
                "llaves": firma_electronica["llaves"],
                "firmantes": jsonFirmantes,
                "qr_url_segura": qr_url,
                "dynamodb": dynamo_ref,
                "file": docFirmadoBase64,
            })

        response_payload = response_array if len(response_array) > 1 else response_array[0]
        return Response(json.dumps(response_payload), status=200, mimetype='application/json')
    except Exception as e:
        logging.error("type error: " + str(e))
        return _build_error_response(e)
    finally:
        for f in archivos_temporales:
            try:
                if os.path.exists(f):
                    os.remove(f)
            except Exception:
                pass


def getMetadatosReporteDiplomas(data):
    """Consulta interna de enlaces QR por UUID para Diplomas."""
    from services.document_store import get_firmas_metadata_por_uuid

    authorization = request.headers.get("Authorization", "")
    if not authorization.startswith("Bearer ") or not authorization[7:].strip():
        return Response(json.dumps({"Error": "Authorization Bearer requerido"}), status=401, mimetype="application/json")
    if not isinstance(data, dict):
        return Response(json.dumps({"Error": "Cuerpo JSON inválido"}), status=400, mimetype="application/json")
    try:
        firmas = get_firmas_metadata_por_uuid(data.get("uuid_documentos"))
        return Response(json.dumps({"firmas": firmas}), status=200, mimetype="application/json")
    except ValueError as error:
        status = 409 if str(error).startswith("múltiples firmas") else 400
        return Response(json.dumps({"Error": str(error)}), status=status, mimetype="application/json")
    except Exception:
        logging.getLogger(__name__).exception("Error al consultar metadatos para reporte de diplomas")
        return Response(json.dumps({"Error": "No fue posible consultar metadatos del reporte"}), status=500, mimetype="application/json")


def getFirmaElectronicaV2(firma_id, sk=None):
    try:
        item = get_firma_metadata(firma_id, sk)
        if not item:
            return Response(json.dumps({'Status':'404','Error':'firma_electronica not found'}), status=404, mimetype='application/json')
        # Historical records remain untouched; private keys never leave this API.
        item = dict(item)
        keys = item.get("llaves")
        if keys:
            keys = json.loads(keys) if isinstance(keys, str) else dict(keys)
            keys.pop("llave_privada", None)
            item["llaves"] = json.dumps(keys) if isinstance(item["llaves"], str) else keys
        return Response(json.dumps(item), status=200, mimetype='application/json')
    except Exception as e:
        logging.error("type error: " + str(e))
        return _build_error_response(e)


def postVerify(data):
    """
        Verificar firma electrónica de documentos (pdf) cargados y firmados digitalmente,

        Parameters
        ----------
        body : json
            json con hash de firma electrónica
        nuxeo : Nuxeo
            cliente nuxeo

        Return
        ----------
        json : info documento si existe firma electrónica
    """
    response_array = []
    try:
        for i in range(len(data)):
            _normalize_verify_upload_fields(data[i])
            if str(data[i]["firma"]) == "":
                error_dict = {'Status': "Field firma is required", 'Code': '400'}
                return Response(json.dumps(error_dict), status=400, mimetype='application/json')
            resFirma = requests.get(get_documentos_crud_url()+'firma_electronica/'+str(data[i]["firma"]))
            responseGetFirma = _decode_json_response(resFirma, "documentos_crud firma_electronica")
            if responseGetFirma["DocumentoId"]["Enlace"]=="":
                error_dict = {'Message': "document not signed", 'code': '404'}
                return Response(json.dumps(error_dict), status=404, mimetype='application/json')
            elif responseGetFirma["DocumentoId"]["Enlace"]!="":
                resNuxeo = requests.get(get_gestor_documental_url()+'document/'+str(responseGetFirma["DocumentoId"]["Enlace"]))
                responseNuxeo = _decode_json_response(resNuxeo, "gestor_documental document")
                #INICIO COMPARACIÓN
                llavesFirmaBD = json.loads(responseGetFirma["Llaves"])
                llavePublicaFirmaBD = llavesFirmaBD["llave_publica"]
                firmaBD = llavesFirmaBD["firma"]
                base64User = data[i]["fileUp"]
                urlFileUp = data[i]["urlFileUp"]
                fileEqual = True #Por defecto true ya que de ser así sólo se muestra un Doc
                public_key = load_pem_public_key(base64.b64decode(llavePublicaFirmaBD))
                if base64User != "":
                    try:
                        public_key.verify(
                            base64.urlsafe_b64decode(firmaBD),
                            base64User.encode('utf-8'),
                            padding.PSS(
                                mgf=padding.MGF1(hashes.SHA256()),
                                salt_length=padding.PSS.MAX_LENGTH
                            ),
                            hashes.SHA256()
                        )
                        fileEqual = True
                    except Exception as e:
                        fileEqual = False
                #FIN COMPARACIÓN
                responseNuxeo['fileEqual'] = fileEqual
                responseNuxeo['urlFileUp'] = urlFileUp
                response_array.append(responseNuxeo)
            else:
                error_dict = {'Message': "electronic signatures do not match", 'code': '404'}
                return Response(json.dumps(error_dict), status=404, mimetype='application/json')
        return Response(json.dumps({'Status':'200', 'res':response_array}), status=200, mimetype='application/json')
    except Exception as e:
            if str(e) == "'firma'":
                error_dict = {'Status':'the field firma is required','Code':'400'}
                return Response(json.dumps(error_dict), status=400, mimetype='application/json')
            elif '400' in str(e):
                DicStatus = {'Status':'invalid request body', 'Code':'400'}
                return Response(json.dumps(DicStatus), status=400, mimetype='application/json')
            return Response(json.dumps({'Status':'500','Error':str(e)}), status=500, mimetype='application/json')

def FirmaMultiple(data):
    """
        Estampa información de firmantes y la fecha en la que se estampa

        Parameters
        ----------
        body : json
            json con parametros como tipoDocumento, nombre, descripcion, metadatos, base64, firmantes y representantes
        nuxeo : Nuxeo
            cliente nuxeo

        Return
        ----------
        json : info documento
    """
    response_array=[]
    archivos_temporales = []

    try:
        _normalize_representantes(data)
        _validate_firmantes(data)
        for i in range(len(data)):

            nombreGenerado = uuid.uuid4()
            archivoAFirmar = f"./documents/{nombreGenerado}ToSign.pdf"
            archivoFirma = f"./documents/{nombreGenerado}signature.pdf"
            archivoFirmado = f"./documents/{nombreGenerado}Signed.pdf"
            archivos_temporales.extend([
                archivoAFirmar,
                archivoFirma,
                archivoFirmado
            ])

            if len(str(data[i]['file'])) < 1000:
                error_dict = {
                    'Status':'invalid pdf file',
                    'Code':'400'
                }
                return Response(json.dumps(error_dict), status=400, mimetype='application/json')
            IdDocumento = data[i]['IdTipoDocumento']
            res = requests.get(get_documentos_crud_url()+'tipo_documento/'+str(IdDocumento))

            if res.status_code != 200:
                return Response(json.dumps({'Status':'404','Error': str("the id "+str(data[i]['IdTipoDocumento'])+" does not exist in documents_crud")}), status=404, mimetype='application/json')
            #Verificar que el base64 sea un pdf
            if not ElectronicSign.verificaEsPdf(data[i]['file']):
                error_dict = {
                    'Status':'El archivo no es un pdf',
                    'Code':'400'
                }
                return Response(json.dumps(error_dict), status=400, mimetype='application/json')
            #Fin verificar que el base 64 sea un pdf
            res_json = json.loads(res.content.decode('utf8').replace("'", '"'))
            blob = base64.b64decode(data[i]['file'])
            with open(os.path.expanduser(archivoAFirmar), 'wb') as fout:
                fout.write(blob)
            jsonFirmantes = _build_storage_signature_payload(
                data[i]["firmantes"],
                data[i]["representantes"],
            )
            all_metadata = json.dumps(data[i]["metadatos"])
            DicPostDoc = {
                'Metadatos': all_metadata,
                'Nombre': data[i]['nombre'],
                "Descripcion": data[i]['descripcion'],
                'TipoDocumento':  res_json,
                'Activo': True
            }
            resPost = requests.post(get_documentos_crud_url()+'documento', json=DicPostDoc).content
            responsePostDoc = json.loads(resPost.decode("utf8"))
            electronicSign = ElectronicSign()
            objFirmaElectronica = {
                "Activo": True,
                "CodigoAutenticidad": '',
                "FirmaEncriptada": '',
                "Firmantes": json.dumps(jsonFirmantes),
                "Llaves": json.dumps({}),
                "DocumentoId": {"Id": responsePostDoc["Id"]},
            }

            if data[i]["etapa_firma"] == 3:
                reqPostFirma = requests.post(get_documentos_crud_url()+'firma_electronica', json=objFirmaElectronica).content
                responsePostFirma = json.loads(reqPostFirma.decode('utf8').replace("'", '"'))
                qr_url = build_qr_url(responsePostFirma["Id"], responsePostDoc["Id"])
                datos = {
                    "firma": responsePostFirma["Id"],
                    "firmantes": data[i]["firmantes"],
                    "representantes": data[i]["representantes"],
                    "tipo_documento": res_json["Nombre"],
                    "tipo_firma": data[i]["etapa_firma"],
                    "qr_url": qr_url
                }
            else:
                datos = {
                    "firmantes": data[i]["firmantes"],
                    "representantes": data[i]["representantes"],
                    "tipo_documento": res_json["Nombre"],
                    "tipo_firma": data[i]["etapa_firma"]
                }
            electronicSign.estamparFirmaElectronica(datos, archivoAFirmar, archivoFirma, archivoFirmado)

            # ------- LÓGICA CONDICIONADA ----

            if data[i]["etapa_firma"] == 3:
                metaDatos = data[i]["metadatos"]
                jsonFirmantesCompletos = _build_storage_signature_payload(
                    metaDatos['firmantes'],
                    metaDatos["representantes"],
                )
                firma_electronica = firmar(str(electronicSign.docFirmadoBase64(archivoFirmado)))
                #Inicio update firma
                objFirmaElectronica = {
                    "Activo": True,
                    "CodigoAutenticidad": firma_electronica["codigo_autenticidad"],
                    "FirmaEncriptada": firma_electronica["llaves"]["firma"],
                    "Firmantes": json.dumps(jsonFirmantesCompletos),
                    "Llaves": json.dumps(firma_electronica["llaves"]),
                    "DocumentoId": {"Id": responsePostDoc["Id"]},
                }
                reqFirma = requests.put(get_documentos_crud_url()+ 'firma_electronica/' + responsePostFirma["Id"], json=objFirmaElectronica)
                if reqFirma.status_code != 200:
                    return Response(json.dumps({'Status':'404','Error': str("the id "+str(responsePostFirma["Id"])+" does not exist in documents_crud")}), status=404, mimetype='application/json')
                #fin update firma

                #Inicio modificación metadatos de firma
                firma_electronica.pop("llaves")
                if qr_url:
                    firma_electronica["qr_url_segura"] = qr_url
                #Fin modificación
                all_metadata = json.dumps({**firma_electronica, **data[i]["metadatos"], **jsonFirmantesCompletos})

            putUpdateJson = [{
                "IdTipoDocumento": data[i]['IdTipoDocumento'],
                "nombre": data[i]['nombre'],
                "metadatos": all_metadata,
                "descripcion": data[i]['descripcion'],
                "file": str(electronicSign.docFirmadoBase64(archivoFirmado)),
                "idDocumento": responsePostDoc["Id"]
            }]
            reqPutFirma = requests.put(get_gestor_documental_url()+'document/putUpdate', json=putUpdateJson).content
            responsePutUpdate = json.loads(reqPutFirma.decode("utf8"))
            response_array.append(responsePutUpdate)
        responsePutUpdate = response_array if len(response_array) > 1 else responsePutUpdate

        return Response(json.dumps(responsePutUpdate), status=200, mimetype='application/json')
    except Exception as e:
        logging.error("type error: " + str(e))

        if str(e) == "'IdTipoDocumento'":
            error_dict = {'Status':'the field IdTipoDocumento is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'nombre'":
            error_dict = {'Status':'the field nombre is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'file'":
            error_dict = {'Status':'the field file is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'metadatos'":
            error_dict = {'Status':'the field metadatos is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'descripcion'":
            error_dict = {'Status':'the field descripcion is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'representantes'":
            error_dict = {'Status':'the field representantes is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif str(e) == "'firmantes'":
            error_dict = {'Status':'the field firmantes is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif 'firmante nombre is required' in str(e):
            error_dict = {'Status':'the field firmantes.nombre is required','Code':'400'}
            return Response(json.dumps(error_dict), status=400, mimetype='application/json')
        elif '400' in str(e):
            DicStatus = {'Status':'invalid request body', 'Code':'400'}
            return Response(json.dumps(DicStatus), status=400, mimetype='application/json')
        return Response(json.dumps({'Status':'500','Error':str(e)}), status=500, mimetype='application/json')
    finally:
        for f in archivos_temporales:
            try:
                if os.path.exists(f):
                    os.remove(f)
            except Exception:
                pass


def resolveSecureQr(data):
    try:
        token = _get_qr_id(data)
        validate_qr_token(token)
        front_base_url = get_qr_base_url()
        if not front_base_url:
            return Response(
                json.dumps({'Status':'404','Error':'QR client URL not configured'}),
                status=404,
                mimetype='application/json'
            )
        separator = "&" if "?" in front_base_url else "?"
        return Response(
            json.dumps({'Status': '200', 'redirect': f"{front_base_url}{separator}id_verificacion={token}"}),
            status=200,
            mimetype='application/json'
        )
    except ValueError as e:
        return Response(json.dumps({'Status':'400','Error':str(e)}), status=400, mimetype='application/json')
    except Exception as e:
        return Response(json.dumps({'Status':'500','Error':str(e)}), status=500, mimetype='application/json')


def resolveSecureQrData(data):
    try:
        token = _get_qr_id(data)
        payload = validate_qr_token(token)
        if payload.get("repositorio_documental") == "diplomas":
            from controllers.verification import resolve_diploma_qr
            return resolve_diploma_qr(payload, token, include_file=False)
        resFirma = requests.get(get_documentos_crud_url()+'firma_electronica/'+str(payload["firma_id"]))
        if resFirma.status_code != 200:
            return Response(json.dumps({'Status':'404','Error':'firma_electronica not found'}), status=404, mimetype='application/json')

        responseGetFirma = json.loads(resFirma.content.decode('utf8').replace("'", '"'))
        documento = responseGetFirma.get("DocumentoId", {})
        if str(documento.get("Id", "")) != payload["documento_id"]:
            return Response(json.dumps({'Status':'403','Error':'QR token/document mismatch'}), status=403, mimetype='application/json')

        enlace = documento.get("Enlace", "")
        if not enlace:
            return Response(json.dumps({'Status':'404','Error':'signed document link not available'}), status=404, mimetype='application/json')

        gestor_documento_url = get_gestor_documental_url().rstrip("/") + '/document/' + str(enlace)
        resDocumento = requests.get(gestor_documento_url)
        if resDocumento.status_code != 200:
            return Response(json.dumps({'Status':'404','Error':'document not found in gestor_documental_mid'}), status=404, mimetype='application/json')

        responseDocumento = json.loads(resDocumento.content.decode('utf8').replace("'", '"'))
        file_content = responseDocumento.get("file:content", {})
        filename = file_content.get("name") or responseDocumento.get("dc:title") or f"{enlace}.pdf"

        response_payload = {
            "Status": "200",
            "res": {
                "firma_id": payload["firma_id"],
                "filename": filename,
                "id_verificacion": token,
                "file_path": "/qr/file",
            }
        }
        return Response(json.dumps(response_payload), status=200, mimetype='application/json')
    except ValueError as e:
        return Response(json.dumps({'Status':'400','Error':str(e)}), status=400, mimetype='application/json')
    except Exception as e:
        return Response(json.dumps({'Status':'500','Error':str(e)}), status=500, mimetype='application/json')


def resolveSecureQrFile(data):
    try:
        token = _get_qr_id(data)
        payload = validate_qr_token(token)
        if payload.get("repositorio_documental") == "diplomas":
            from controllers.verification import resolve_diploma_qr
            return resolve_diploma_qr(payload, token, include_file=True)
        resFirma = requests.get(get_documentos_crud_url()+'firma_electronica/'+str(payload["firma_id"]))
        if resFirma.status_code != 200:
            return Response(json.dumps({'Status':'404','Error':'firma_electronica not found'}), status=404, mimetype='application/json')

        responseGetFirma = json.loads(resFirma.content.decode('utf8').replace("'", '"'))
        documento = responseGetFirma.get("DocumentoId", {})
        if str(documento.get("Id", "")) != payload["documento_id"]:
            return Response(json.dumps({'Status':'403','Error':'QR token/document mismatch'}), status=403, mimetype='application/json')

        enlace = documento.get("Enlace", "")
        if not enlace:
            return Response(json.dumps({'Status':'404','Error':'signed document link not available'}), status=404, mimetype='application/json')

        gestor_documento_url = get_gestor_documental_url().rstrip("/") + '/document/' + str(enlace)
        resDocumento = requests.get(gestor_documento_url)
        if resDocumento.status_code != 200:
            return Response(json.dumps({'Status':'404','Error':'document not found in gestor_documental_mid'}), status=404, mimetype='application/json')

        responseDocumento = json.loads(resDocumento.content.decode('utf8').replace("'", '"'))
        base64_file = responseDocumento.get("file", "")
        if not base64_file:
            return Response(json.dumps({'Status':'404','Error':'document content not available'}), status=404, mimetype='application/json')

        try:
            binary_file = base64.b64decode(base64_file)
        except Exception:
            return Response(json.dumps({'Status':'500','Error':'invalid document base64 content'}), status=500, mimetype='application/json')

        file_content = responseDocumento.get("file:content", {})
        mime_type = file_content.get("mime-type", "application/pdf")
        filename = file_content.get("name") or responseDocumento.get("dc:title") or f"{enlace}.pdf"
        content_disposition = f'inline; filename="{filename}"'

        best_match = request.accept_mimetypes.best_match([mime_type, "application/json"])
        if best_match == mime_type:
            return Response(
                binary_file,
                status=200,
                mimetype=mime_type,
                headers={"Content-Disposition": content_disposition},
            )

        response_payload = {
            "Status": "200",
            "res": {
                "id_verificacion": token,
                "filename": filename,
                "mime_type": mime_type,
                "encoding": "base64",
                "content_disposition": content_disposition,
                "file": base64_file,
            }
        }
        return Response(json.dumps(response_payload), status=200, mimetype='application/json')
    except ValueError as e:
        return Response(json.dumps({'Status':'400','Error':str(e)}), status=400, mimetype='application/json')
    except Exception as e:
        return Response(json.dumps({'Status':'500','Error':str(e)}), status=500, mimetype='application/json')

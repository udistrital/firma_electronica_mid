"""Verificación de diplomas privados; nunca entrega material de firma al cliente."""
import base64
import hashlib
import json
from urllib.parse import urlsplit
from uuid import UUID

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from conf.conf import get_diplomas_mid_url
from services.document_store import build_document_sk, get_firma_metadata


class VerificationError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def diploma_metadata(payload):
    """Solo un token ya validado puede autorizar una lectura de diploma."""
    try:
        identifier = str(UUID(str(payload['uuid_documento'])))
        document_id = int(payload['documento_id'])
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise VerificationError(400, 'Token de diploma incompleto') from exc
    if document_id <= 0 or payload.get('repositorio_documental') != 'diplomas':
        raise VerificationError(403, 'Repositorio de documento inválido')
    metadata = get_firma_metadata(identifier, build_document_sk('diplomas', document_id))
    if not metadata:
        raise VerificationError(404, 'Firma electrónica no encontrada')
    if (metadata.get('activo') is not True
            or metadata.get('repositorio_documental') != 'diplomas'
            or str(metadata.get('documento_id')) != str(document_id)
            or metadata.get('uuid_documento') != identifier
            or str(metadata.get('firma_id')) != str(payload.get('firma_id'))):
        raise VerificationError(403, 'Token y metadatos del documento no coinciden')
    return metadata


def verify_pdf_signature(metadata, binary):
    """RSA se calcula sobre base64 canónico del PDF, como en emisión."""
    if hashlib.sha256(binary).hexdigest() != metadata.get('hash_sha256'):
        return False
    keys = metadata.get('llaves')
    keys = json.loads(keys) if isinstance(keys, str) else keys
    public_key = load_pem_public_key(base64.urlsafe_b64decode(keys['llave_publica']))
    try:
        public_key.verify(
            base64.urlsafe_b64decode(keys['firma']),
            base64.b64encode(binary),
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.MAX_LENGTH),
            hashes.SHA256(),
        )
    except InvalidSignature:
        return False
    return True


def _request_diploma(token, accept):
    base = get_diplomas_mid_url()
    parsed = urlsplit(base)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.query or parsed.fragment or parsed.username:
        raise VerificationError(503, 'Servicio de diplomas no configurado correctamente')
    endpoint = base.removesuffix('/v1') + '/v1/diplomas/verificacion/archivo'
    headers = {'Accept': accept}
    try:
        # No seguir redirecciones: el token solo se entrega al destino configurado.
        response = requests.post(endpoint, json={'id_verificacion': token},
                                 headers=headers,
                                 timeout=(5, 45), allow_redirects=False)
    except requests.Timeout as exc:
        raise VerificationError(504, 'Diplomas no respondió a tiempo') from exc
    except requests.RequestException as exc:
        raise VerificationError(502, 'No fue posible consultar Diplomas') from exc
    return response


def diploma_file(metadata, token):
    """Diplomas autoriza el QR con Firma y recupera el original con su propio rol S3."""
    response = _request_diploma(token, 'application/pdf')
    try:
        if response.status_code != 200:
            status = response.status_code if response.status_code in (400, 403, 404, 409, 504) else 502
            raise VerificationError(status, 'No fue posible recuperar el diploma original')
        if response.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/pdf':
            raise VerificationError(502, 'Diplomas devolvió un archivo inválido')
        binary = response.content
        if not binary.startswith(b'%PDF-') or not verify_pdf_signature(metadata, binary):
            raise VerificationError(409, 'El PDF almacenado no coincide con la firma electrónica')
        return binary, 'diploma.pdf'
    finally:
        response.close()


def diploma_presentation(metadata, token):
    """Comprueba original y convierte su primera página en una imagen irreversiblemente pixelada."""
    import io
    import subprocess
    import tempfile
    from pathlib import Path

    from PIL import Image

    binary, _filename = diploma_file(metadata, token)
    nombre, titulo = diploma_public_metadata(metadata, binary)
    with tempfile.TemporaryDirectory(prefix='diploma-preview-') as folder:
        source = Path(folder) / 'original.pdf'
        target = Path(folder) / 'pixelado'
        source.write_bytes(binary)
        try:
            subprocess.run(['pdftoppm', '-f', '1', '-singlefile', '-scale-to', '240', '-png',
                            str(source), str(target)], check=True, capture_output=True, timeout=20)
            with Image.open(str(target) + '.png') as thumbnail:
                # Degradar el detalle antes de codificar: el Base64 contiene solo esta vista pixelada.
                enlarged = thumbnail.convert('RGB').resize((1080, round(1080 * thumbnail.height / thumbnail.width)), Image.Resampling.NEAREST)
                enlarged = _watermark_diploma_preview(enlarged)
                output = io.BytesIO()
                enlarged.save(output, format='PNG')
        except (OSError, subprocess.SubprocessError) as exc:
            raise VerificationError(502, 'No fue posible generar la vista del diploma') from exc
    return {'verificado': True, 'nombre_estudiante': nombre.strip(), 'titulo_otorgado': titulo.strip(),
            'imagen_pixelada': base64.b64encode(output.getvalue()).decode('ascii')}


def _watermark_diploma_preview(image):
    """Incorpora el aviso a los píxeles, sin depender de estilos del cliente ni fuentes externas."""
    from PIL import Image, ImageDraw, ImageFont

    text = 'VISTA DE VERIFICACIÓN · SIN VALIDEZ COMO DIPLOMA'
    font = ImageFont.load_default()
    bounds = ImageDraw.Draw(image).textbbox((0, 0), text, font=font)
    mask = Image.new('L', (bounds[2] - bounds[0] + 8, bounds[3] - bounds[1] + 8), 0)
    ImageDraw.Draw(mask).text((4 - bounds[0], 4 - bounds[1]), text, font=font, fill=120)
    width = round(image.width * .9)
    mask = mask.resize((width, round(width * mask.height / mask.width)), Image.Resampling.LANCZOS)
    mask = mask.rotate(18, expand=True, resample=Image.Resampling.BICUBIC)
    stamp = Image.new('RGB', mask.size, (157, 36, 36))
    # Dejar el encabezado visible; marcar datos y firmas en la propia imagen descargable.
    for center in (.58, .86):
        position = ((image.width - mask.width) // 2, round(image.height * center - mask.height / 2))
        image.paste(stamp, position, mask)
    return image


def diploma_public_metadata(metadata, binary):
    """Dynamo es fuente principal; diplomas históricos usan solo texto del PDF ya verificado."""
    import io
    import re

    from pypdf import PdfReader

    nombre = metadata.get('nombre_estudiante')
    titulo = metadata.get('titulo_otorgado')
    if isinstance(nombre, str) and nombre.strip() and isinstance(titulo, str) and titulo.strip():
        return nombre.strip(), titulo.strip()
    try:
        page = PdfReader(io.BytesIO(binary)).pages[0]
        text = page.extract_text() or ''
        # Marcadores de la plantilla institucional; nunca inferir nombres si no coincide.
        matches = list(re.finditer(r'CONFIERE\s+EL\s+T[IÍ]TULO\s+DE\s*\n(?P<titulo>.+?)\n\s*A\s*\n(?P<nombre>.+?)\n\s*Con\s+C\.C\.\s*No\.', text, re.IGNORECASE | re.DOTALL))
        if len(matches) != 1:
            raise ValueError('Plantilla no reconocida')
        nombre = ' '.join(matches[0]['nombre'].split())
        titulo = ' '.join(matches[0]['titulo'].split())
        if not nombre or not titulo or len(nombre) > 300 or len(titulo) > 500:
            raise ValueError('Datos incompletos')
        return nombre, titulo
    except Exception as exc:
        raise VerificationError(409, 'Diploma histórico sin metadatos de nombre y título disponibles') from exc

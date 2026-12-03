import base64
import hashlib
import io
import json
from unittest.mock import Mock, patch

import pytest
from flask import Flask
from PIL import Image
from reportlab.pdfgen import canvas

from models.firma import firmar
from services.diploma_verification import VerificationError, diploma_presentation


@pytest.fixture
def presentation_data(monkeypatch):
    monkeypatch.setenv('DIPLOMAS_MID_URL', 'https://diplomas.test/diplomas_mid')
    pdf = io.BytesIO()
    document = canvas.Canvas(pdf, pagesize=(720, 500))
    for y, text in [(400, 'CONFIERE EL TITULO DE'), (370, 'Ingeniería Electrónica'), (340, 'A'), (310, 'Estudiante de prueba'), (280, 'Con C.C. No. 123')]:
        document.drawString(40, y, text)
    document.save()
    binary = pdf.getvalue()
    signature = firmar(base64.b64encode(binary).decode('ascii'))
    metadata = {'hash_sha256': hashlib.sha256(binary).hexdigest(), 'llaves': json.dumps(signature['llaves']),
                'firma_id': 'test-firma', 'nombre_estudiante': 'Estudiante de prueba', 'titulo_otorgado': 'Ingeniería Electrónica'}
    response = Mock(status_code=200, content=binary, headers={'Content-Type': 'application/pdf'})
    return metadata, response


def test_presentation_contains_only_pixelated_image_and_public_metadata(presentation_data):
    metadata, response = presentation_data
    with patch('services.diploma_verification.requests.post', return_value=response):
        result = diploma_presentation(metadata, 'id_verificacion')
    assert result['verificado'] is True
    assert result['nombre_estudiante'] == 'Estudiante de prueba'
    assert result['titulo_otorgado'] == 'Ingeniería Electrónica'
    assert set(result) == {'verificado', 'nombre_estudiante', 'titulo_otorgado', 'imagen_pixelada'}
    with Image.open(io.BytesIO(base64.b64decode(result['imagen_pixelada']))) as image:
        assert image.format == 'PNG'
        assert image.width == 1080
        assert image.mode == 'RGB'
        # The preview keeps pixel blocks while retaining the institutional heading.
        assert image.getpixel((0, 0)) == image.getpixel((1, 0))
        # This fixture contains black text only: red pixels must be the burned-in notice.
        # Checking the decoded PNG proves the watermark travels inside the Base64.
        pixels = image.tobytes()
        notice_rows = [offset // (image.width * 3) for offset in range(0, len(pixels), 3)
                       if pixels[offset] - pixels[offset + 1] > 20 and pixels[offset] - pixels[offset + 2] > 20]
        assert len(notice_rows) > 1000
        assert min(notice_rows) > image.height * .2
        assert max(notice_rows) > image.height * .8
    response.close.assert_called_once()


def test_altered_pdf_never_generates_success_or_preview(presentation_data):
    metadata, response = presentation_data
    response.content = b'%PDF-alterado'
    with patch('services.diploma_verification.requests.post', return_value=response), \
            patch('subprocess.run') as renderer, pytest.raises(VerificationError) as error:
        diploma_presentation(metadata, 'id_verificacion')
    assert error.value.status == 409
    renderer.assert_not_called()


def test_unrecognized_historical_document_fails_closed():
    from services.diploma_verification import diploma_public_metadata

    with pytest.raises(VerificationError) as error:
        diploma_public_metadata({}, b'%PDF-invalid')
    assert error.value.status == 409


def test_public_route_never_returns_original_pdf(presentation_data):
    from routers.router import api_bp

    metadata, response = presentation_data
    app = Flask('diploma-presentation')
    app.register_blueprint(api_bp)
    with app.test_client() as browser, \
            patch('controllers.controllerFirma.validate_qr_token', return_value={'repositorio_documental': 'diplomas'}), \
            patch('controllers.verification.diploma_metadata', return_value=metadata), \
            patch('services.diploma_verification.requests.post', return_value=response):
        result = browser.post('/api/v1/qr', json={'id_verificacion': 'signed-token'})
    assert result.status_code == 200
    assert result.headers['Cache-Control'] == 'no-store'
    assert result.json['res']['firma_id'] == 'test-firma'
    assert 'file' not in result.json['res']
    assert 'llaves' not in result.json['res']


def test_invalid_qr_never_downloads_or_renders_original():
    from controllers.verification import resolve_diploma_presentation

    with Flask('invalid').test_request_context(), \
            patch('services.qr_security.validate_qr_token', side_effect=ValueError('invalid')), \
            patch('controllers.verification.diploma_presentation') as render:
        result = resolve_diploma_presentation({'id_verificacion': 'invalid'})
    assert result.status_code == 400
    render.assert_not_called()


def test_presentation_requires_no_bearer_for_metadata_lookup(presentation_data):
    from routers.router import api_bp

    metadata, response = presentation_data
    app = Flask('diploma-authorization')
    app.register_blueprint(api_bp)
    with app.test_client() as browser, \
            patch('controllers.controllerFirma.validate_qr_token', return_value={'repositorio_documental': 'diplomas'}), \
            patch('controllers.verification.diploma_metadata', return_value=metadata), \
            patch('services.diploma_verification.requests.post', return_value=response) as upstream:
        result = browser.post('/api/v1/qr', json={'id_verificacion': 'signed-token'},
                              headers={'Authorization': 'Bearer test-gateway-token'})
    assert result.status_code == 200
    assert upstream.call_args.kwargs['headers'] == {'Accept': 'application/pdf'}
    assert upstream.call_args.kwargs['json'] == {'id_verificacion': 'signed-token'}


def test_existing_diploma_uses_verified_pdf_when_dynamo_has_no_public_fields(presentation_data):
    metadata, response = presentation_data
    metadata.pop('nombre_estudiante')
    metadata.pop('titulo_otorgado')
    with patch('services.diploma_verification.requests.post', return_value=response):
        result = diploma_presentation(metadata, 'id_verificacion')
    assert result['nombre_estudiante'] == 'Estudiante de prueba'
    assert result['titulo_otorgado'] == 'Ingeniería Electrónica'
    response.json.assert_not_called()


def test_emission_saves_public_fields_in_existing_dynamo_record(monkeypatch, tmp_path):
    from controllers import controllerFirma

    monkeypatch.chdir(tmp_path)
    (tmp_path / 'documents').mkdir()
    item = {'documento_id': 7, 'repositorio_documental': 'diplomas', 'nombre': 'Diploma',
            'descripcion': 'Prueba', 'file': base64.b64encode(b'%PDF-test' * 200).decode(),
            'metadatos': {'nombre_estudiante': 'Estudiante de prueba', 'titulo_otorgado': 'Ingeniería'},
            'firmantes': [{'nombre': 'Firmante'}], 'representantes': []}
    with patch.object(controllerFirma, 'ElectronicSign') as sign, \
            patch.object(controllerFirma, 'build_qr_url', return_value='https://qr.test'), \
            patch.object(controllerFirma, 'finalize_pdfa', return_value=(b'%PDF-final', b'report')), \
            patch.object(controllerFirma, 'put_firma_metadata', return_value={}) as store:
        sign.verificaEsPdf.return_value = True
        result = controllerFirma.postFirmaElectronicaV2([item])
    assert result.status_code == 200
    saved = store.call_args.args[0]
    assert saved['nombre_estudiante'] == 'Estudiante de prueba'
    assert saved['titulo_otorgado'] == 'Ingeniería'

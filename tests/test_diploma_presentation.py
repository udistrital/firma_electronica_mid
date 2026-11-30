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
    document.drawString(40, 400, 'Diploma de prueba - Nombre del estudiante')
    document.drawString(40, 350, 'Ingenieria Electronica')
    document.save()
    binary = pdf.getvalue()
    signature = firmar(base64.b64encode(binary).decode('ascii'))
    metadata = {'hash_sha256': hashlib.sha256(binary).hexdigest(), 'llaves': json.dumps(signature['llaves']),
                'firma_id': 'test-firma'}
    payload = {'file': base64.b64encode(binary).decode('ascii'),
               'metadatos': {'nombre_estudiante': 'Estudiante de prueba', 'titulo_otorgado': 'Ingeniería Electrónica'}}
    response = Mock(status_code=200)
    response.json.return_value = payload
    return metadata, response


def test_presentation_contains_only_pixelated_image_and_public_metadata(presentation_data):
    metadata, response = presentation_data
    with patch('services.diploma_verification.requests.post', return_value=response):
        result = diploma_presentation(metadata, 'token')
    assert result['verificado'] is True
    assert result['nombre_estudiante'] == 'Estudiante de prueba'
    assert result['titulo_otorgado'] == 'Ingeniería Electrónica'
    assert set(result) == {'verificado', 'nombre_estudiante', 'titulo_otorgado', 'imagen_pixelada'}
    with Image.open(io.BytesIO(base64.b64decode(result['imagen_pixelada']))) as image:
        assert image.format == 'PNG'
        assert image.width == 1080
        # Neighboring pixels repeat because the source was rendered at just 72 pixels.
        assert image.getpixel((0, 0)) == image.getpixel((1, 0))
    response.close.assert_called_once()


def test_altered_pdf_never_generates_success_or_preview(presentation_data):
    metadata, response = presentation_data
    response.json.return_value['file'] = base64.b64encode(b'%PDF-alterado').decode('ascii')
    with patch('services.diploma_verification.requests.post', return_value=response), \
            patch('subprocess.run') as renderer, pytest.raises(VerificationError) as error:
        diploma_presentation(metadata, 'token')
    assert error.value.status == 409
    renderer.assert_not_called()


def test_missing_degree_is_rejected(presentation_data):
    metadata, response = presentation_data
    response.json.return_value['metadatos']['titulo_otorgado'] = ''
    with patch('services.diploma_verification.requests.post', return_value=response), pytest.raises(VerificationError):
        diploma_presentation(metadata, 'token')


def test_public_route_never_returns_original_pdf(presentation_data):
    from routers.router import api_bp

    metadata, response = presentation_data
    app = Flask('diploma-presentation')
    app.register_blueprint(api_bp)
    with app.test_client() as browser, \
            patch('services.qr_security.validate_qr_token', return_value={'repositorio_documental': 'diplomas'}), \
            patch('controllers.verification.diploma_metadata', return_value=metadata), \
            patch('services.diploma_verification.requests.post', return_value=response):
        result = browser.post('/api/v1/qr/diploma', json={'token': 'signed-token'})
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
        result = resolve_diploma_presentation({'token': 'invalid'})
    assert result.status_code == 400
    render.assert_not_called()

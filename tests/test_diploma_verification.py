import base64
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import pytest
import requests
from flask import Flask

from controllers.verification import resolve_diploma_qr, verify_manual
from models.firma import firmar
from services.diploma_verification import (
    VerificationError,
    diploma_file,
    diploma_metadata,
)

IDENTIFIER = '00000000-0000-0000-0000-000000000001'
PDF = b'%PDF-1.7\nDiploma firmado\n%%EOF'


@pytest.fixture
def metadata():
    signed = firmar(base64.b64encode(PDF).decode('ascii'))
    return {'firma_id': IDENTIFIER, 'uuid_documento': IDENTIFIER,
            'documento_id': '7', 'repositorio_documental': 'diplomas', 'activo': True,
            'hash_sha256': hashlib.sha256(PDF).hexdigest(),
            'llaves': json.dumps(signed['llaves'])}


@pytest.fixture
def payload():
    return {'firma_id': IDENTIFIER, 'uuid_documento': IDENTIFIER,
            'documento_id': '7', 'repositorio_documental': 'diplomas'}


def test_qr_uses_exact_composite_key(metadata, payload):
    with patch('services.diploma_verification.get_firma_metadata', return_value=metadata) as lookup:
        assert diploma_metadata(payload) == metadata
    lookup.assert_called_once_with(IDENTIFIER, 'repositorio_documental#diplomas#documento_id#7')


@pytest.mark.parametrize('change', [
    {'activo': False}, {'documento_id': '8'}, {'firma_id': 'other'},
    {'uuid_documento': 'other'}, {'repositorio_documental': 'other'},
])
def test_mismatched_metadata_never_authorizes_document(metadata, payload, change):
    with patch('services.diploma_verification.get_firma_metadata', return_value={**metadata, **change}):
        with pytest.raises(VerificationError) as error:
            diploma_metadata(payload)
        assert error.value.status == 403


@pytest.fixture
def diplomas_response(monkeypatch):
    monkeypatch.setenv('DIPLOMAS_MID_URL', 'https://diplomas.test/v1')
    response = Mock(status_code=200, content=PDF, headers={'Content-Type': 'application/pdf'})
    return response


@pytest.mark.parametrize('base,path', [
    ('https://diplomas.test/v1', '/v1/diplomas/verificacion/archivo'),
    ('https://diplomas.test/diplomas_mid', '/diplomas_mid/v1/diplomas/verificacion/archivo'),
])
def test_pdf_is_delegated_and_cryptographically_verified(monkeypatch, metadata, diplomas_response, base, path):
    monkeypatch.setenv('DIPLOMAS_MID_URL', base)
    with patch('services.diploma_verification.requests.post', return_value=diplomas_response) as post:
        assert diploma_file(metadata, 'signed-token') == (PDF, 'diploma.pdf')
    post.assert_called_once_with('https://diplomas.test' + path,
                                json={'id_verificacion': 'signed-token'}, headers={'Accept': 'application/pdf'},
                                timeout=(5, 45), allow_redirects=False)
    diplomas_response.close.assert_called_once()


@pytest.mark.parametrize('content,override', [(b'tampered', {}), (PDF, {'llaves': None})])
def test_tampered_or_missing_signature_never_returns_pdf(metadata, diplomas_response, content, override):
    diplomas_response.content = content
    with Flask('verification').test_request_context(headers={'Accept': 'application/json'}), \
            patch('controllers.verification.diploma_metadata', return_value={**metadata, **override}), \
            patch('services.diploma_verification.requests.post', return_value=diplomas_response):
        response = resolve_diploma_qr({}, 'id_verificacion', include_file=True)
    assert response.status_code in (409, 502)
    assert 'file' not in response.get_json().get('res', {})


@pytest.mark.parametrize('status,expected', [(400, 400), (403, 403), (404, 404), (409, 409), (500, 502), (302, 502)])
def test_diplomas_failure_does_not_return_pdf(metadata, diplomas_response, status, expected):
    diplomas_response.status_code = status
    with patch('services.diploma_verification.requests.post', return_value=diplomas_response), pytest.raises(VerificationError) as error:
        diploma_file(metadata, 'id_verificacion')
    assert error.value.status == expected
    diplomas_response.close.assert_called_once()


@pytest.mark.parametrize('failure,expected', [(requests.Timeout(), 504), (requests.ConnectionError(), 502)])
def test_diplomas_network_failure(metadata, diplomas_response, failure, expected):
    with patch('services.diploma_verification.requests.post', side_effect=failure), pytest.raises(VerificationError) as error:
        diploma_file(metadata, 'id_verificacion')
    assert error.value.status == expected


def test_missing_diplomas_configuration_never_sends_token(monkeypatch, metadata):
    monkeypatch.delenv('DIPLOMAS_MID_URL', raising=False)
    with patch('services.diploma_verification.requests.post') as post, pytest.raises(VerificationError) as error:
        diploma_file(metadata, 'id_verificacion')
    assert error.value.status == 503
    post.assert_not_called()


def test_diplomas_html_response_is_rejected(metadata, diplomas_response):
    diplomas_response.headers = {'Content-Type': 'text/html'}
    with patch('services.diploma_verification.requests.post', return_value=diplomas_response), pytest.raises(VerificationError) as error:
        diploma_file(metadata, 'id_verificacion')
    assert error.value.status == 502


@pytest.mark.parametrize('accept', ['application/json', 'application/pdf'])
def test_qr_file_preserves_client_contract(metadata, accept):
    with Flask('verification').test_request_context(headers={'Accept': accept}), \
            patch('controllers.verification.diploma_metadata', return_value=metadata), \
            patch('controllers.verification.diploma_file', return_value=(PDF, 'diploma.pdf')):
        response = resolve_diploma_qr({}, 'id_verificacion', include_file=True)
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    if accept == 'application/pdf':
        assert response.data == PDF
    else:
        assert base64.b64decode(response.get_json()['res']['file']) == PDF
        assert 'llaves' not in response.get_data(as_text=True)


def test_qr_route_validates_token_and_avoids_legacy_services(metadata, payload):
    from routers.router import api_bp
    app = Flask('verification-route')
    app.register_blueprint(api_bp)
    with app.test_client() as browser, \
            patch('controllers.controllerFirma.validate_qr_token', return_value=payload) as validate, \
            patch('controllers.verification.diploma_metadata', return_value=metadata), \
            patch('controllers.controllerFirma.requests.get') as legacy, \
            patch('controllers.verification.diploma_presentation') as render, \
            patch('controllers.verification.diploma_file') as download:
        response = browser.post('/api/v1/qr', json={'id_verificacion': 'signed-token', 'solo_metadatos': True})
    assert response.status_code == 200
    assert 'file_path' not in response.get_json()['res']
    assert response.get_json()['res']['documento_id'] == '7'
    assert response.get_json()['res']['uuid_documento'] == IDENTIFIER
    assert response.get_json()['res']['repositorio_documental'] == 'diplomas'
    assert response.get_json()['res']['hash_sha256'] == metadata['hash_sha256']
    validate.assert_called_once_with('signed-token')
    legacy.assert_not_called()
    render.assert_not_called()
    download.assert_not_called()


def test_invalid_qr_never_reads_aws():
    from routers.router import api_bp
    app = Flask('invalid-qr')
    app.register_blueprint(api_bp)
    with app.test_client() as browser, \
            patch('controllers.controllerFirma.validate_qr_token', side_effect=ValueError('Invalid QR token')), \
            patch('services.diploma_verification.get_firma_metadata') as lookup:
        response = browser.post('/api/v1/qr', json={'id_verificacion': 'tampered'})
    assert response.status_code == 400
    lookup.assert_not_called()


@pytest.mark.parametrize('content,expected', [(PDF, True), (PDF + b'changed', False)])
@pytest.mark.parametrize('scanner_base', ['https://scanner.test', 'https://scanner.test/', 'https://scanner.test/v1/'])
def test_manual_verification_preserves_contract_and_checks_rsa(monkeypatch, metadata, content, expected, scanner_base):
    monkeypatch.setenv('DIPLOMAS_DYNAMODB_FIRMA_TABLE', 'test-table')
    monkeypatch.setenv('ESCANEAR_ARCHIVO', scanner_base)
    scan = Mock(status_code=200)
    scan.json.return_value = {'statusCode': 200, 'body': '{"status":"clean"}'}
    encoded = base64.b64encode(content).decode('ascii')
    with patch('controllers.verification.requests.post', return_value=scan) as scanner, \
            patch('controllers.verification.get_firma_metadata', return_value=metadata):
        legacy = Mock()
        response = verify_manual([{'firma': IDENTIFIER, 'pdf_base64': encoded, 'urlFileUp': 'blob:client'}], legacy)
    assert response.status_code == 200
    assert response.get_json()['Data']['Verificacion']['fileEqual'] is expected
    assert response.get_json()['Data']['Virus']['archive'] == 'clean'
    scanner.assert_called_once_with('https://scanner.test/v1/verificar', json={'pdf_base64': encoded}, timeout=(5, 30))
    legacy.assert_not_called()


def test_infected_file_does_not_verify_signature(monkeypatch):
    monkeypatch.setenv('ESCANEAR_ARCHIVO', 'https://scanner.test')
    scan = Mock(status_code=200)
    scan.json.return_value = {'status': 'infected'}
    with patch('controllers.verification.requests.post', return_value=scan), \
            patch('controllers.verification.get_firma_metadata') as lookup:
        response = verify_manual([{'firma': IDENTIFIER, 'pdf_base64': base64.b64encode(PDF).decode()}], Mock())
    assert response.get_json()['Data']['Virus']['archive'] == 'infected'
    assert response.get_json()['Data']['Verificacion'] is None
    lookup.assert_not_called()


def test_scanner_failure_is_not_reported_as_clean(monkeypatch):
    monkeypatch.setenv('ESCANEAR_ARCHIVO', 'https://scanner.test')
    with patch('controllers.verification.requests.post', return_value=Mock(status_code=500)):
        response = verify_manual([{'firma': IDENTIFIER, 'pdf_base64': base64.b64encode(PDF).decode()}], Mock())
    assert response.status_code == 502
    assert response.get_json()['Success'] is False


def test_manual_route_legacy_signature_keeps_existing_verifier(monkeypatch):
    monkeypatch.delenv('DIPLOMAS_DYNAMODB_FIRMA_TABLE', raising=False)
    from routers.router import api_bp
    app = Flask('manual-verification-route')
    app.register_blueprint(api_bp)
    with app.test_client() as browser, \
            patch('controllers.verification._scan_pdf', return_value={'archive': 'clean'}), \
            patch('controllers.controllerFirma.postVerify') as legacy:
        from flask import Response
        legacy.return_value = Response('{"res":[{"fileEqual":true}]}', mimetype='application/json')
        response = browser.post('/api/v1/verificar_firma', json=[{
            'firma': IDENTIFIER, 'pdf_base64': base64.b64encode(PDF).decode(), 'urlFileUp': 'blob:client'}])
    assert response.status_code == 200
    assert response.get_json()['Data']['Verificacion']['fileEqual'] is True
    legacy.assert_called_once()


def test_rsa_mismatch_is_rejected_even_when_sha256_matches(metadata):
    from services.diploma_verification import verify_pdf_signature
    metadata['llaves'] = json.dumps(firmar('otro PDF')['llaves'])
    assert verify_pdf_signature(metadata, PDF) is False


def test_missing_scanner_configuration_fails_closed(monkeypatch):
    monkeypatch.delenv('ESCANEAR_ARCHIVO', raising=False)
    with patch('controllers.verification.requests.post') as scanner:
        response = verify_manual([{'firma': IDENTIFIER, 'pdf_base64': base64.b64encode(PDF).decode()}], Mock())
    assert response.status_code == 503
    scanner.assert_not_called()


def test_delegated_pdf_over_real_http(monkeypatch, metadata):
    received = []

    class DiplomasHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers['Content-Length']))
            received.append((self.path, json.loads(body), self.headers.get('Accept')))
            self.send_response(200)
            self.send_header('Content-Type', 'application/pdf')
            self.send_header('Content-Length', str(len(PDF)))
            self.end_headers()
            self.wfile.write(PDF)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), DiplomasHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv('DIPLOMAS_MID_URL', f'http://127.0.0.1:{server.server_port}')
    try:
        with Flask('delegated-pdf').test_request_context(headers={'Accept': 'application/pdf'}), \
                patch('controllers.verification.diploma_metadata', return_value=metadata):
            response = resolve_diploma_qr({}, 'signed-token', include_file=True)
        assert response.status_code == 200
        assert response.data == PDF
        assert response.headers['Cache-Control'] == 'no-store'
        assert received == [('/v1/diplomas/verificacion/archivo', {'id_verificacion': 'signed-token'}, 'application/pdf')]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from flask import Flask

from services.qr_security import build_qr_url, validate_qr_token
from services.secret_manager import reset_secret_cache


@pytest.mark.parametrize('path', ['qr'])
def test_qr_endpoints_require_verification_id_instead_of_auth_token(path):
    from routers.router import api_bp

    app = Flask('qr-id-contract')
    app.register_blueprint(api_bp)
    with app.test_client() as client, patch('controllers.controllerFirma.validate_qr_token') as validate:
        response = client.post('/api/v1/' + path, json={'token': 'legacy-field'})
    assert response.status_code == 400
    validate.assert_not_called()


def test_new_qr_urls_use_id_and_preserve_cipher_validation(monkeypatch):
    monkeypatch.setenv('QR_SECRET_PROVIDER', 'dev')
    monkeypatch.setenv('QR_SECRET_NAME', 'qr-id-key')
    monkeypatch.setenv('QR_SECRET_ACTIVE_VERSION', '1')
    monkeypatch.setenv('QR_SECRET_VERSIONS_JSON', '{"1":"test-only-secret"}')
    monkeypatch.setenv('VERIFICACION_EXTERNA', 'https://verify.test/?lang=es&token=obsolete')
    reset_secret_cache()
    try:
        url = build_qr_url('signature', '7')
        query = parse_qs(urlsplit(url).query)
        assert 'token' not in query
        assert query['lang'] == ['es']
        payload = validate_qr_token(query['id_verificacion'][0])
        assert payload['firma_id'] == 'signature'
        assert payload['documento_id'] == '7'
    finally:
        reset_secret_cache()


def test_static_swagger_has_no_token_field_in_qr_bodies():
    spec = json.loads((Path(__file__).resolve().parents[1] / 'swagger/swagger.json').read_text())
    for path, operations in spec['paths'].items():
        if not path.startswith('/qr'):
            continue
        schema = operations['post']['parameters'][0]['schema']
        if '$ref' in schema:
            schema = spec['definitions'][schema['$ref'].split('/')[-1]]
        assert 'id_verificacion' in schema['properties']
        assert 'token' not in schema['properties']
        assert 'id_verificacion' in schema['required']


def test_qr_has_single_route_and_no_explicit_options_in_swagger():
    import yaml
    from routers.router import api_bp

    root = Path(__file__).resolve().parents[1]
    json_spec = json.loads((root / 'swagger/swagger.json').read_text())
    yaml_spec = yaml.safe_load((root / 'swagger/swagger.yml').read_text())
    assert json_spec == yaml_spec
    for spec in (json_spec, yaml_spec):
        assert [p for p in spec['paths'] if p.startswith('/qr')] == ['/qr']
        assert all('options' not in ops for ops in spec['paths'].values())
    app = Flask('single-qr-route')
    app.register_blueprint(api_bp)
    routes = [rule.rule for rule in app.url_map.iter_rules() if '/qr' in rule.rule]
    assert routes == ['/api/v1/qr']
    with app.test_client() as browser:
        for old in ['resolve', 'file', 'diploma']:
            assert browser.post('/api/v1/qr/' + old, json={'id_verificacion': 'x'}).status_code == 404
        # Runtime CORS preflight remains available, independent of Swagger operations.
        assert browser.options('/api/v1/qr').status_code == 200


@pytest.mark.parametrize('body', [
    {'id_verificacion': 'valid', 'solo_metadatos': 'true'},
    {'id_verificacion': 'valid', 'solo_metadatos': True},
])
def test_metadata_mode_rejects_invalid_type_or_other_repository(body):
    from routers.router import api_bp

    app = Flask('qr-metadata-mode')
    app.register_blueprint(api_bp)
    with app.test_client() as browser, \
            patch('controllers.controllerFirma.validate_qr_token', return_value={'firma_id': '7', 'documento_id': '9'}), \
            patch('controllers.controllerFirma.requests.get') as upstream:
        response = browser.post('/api/v1/qr', json=body)
    assert response.status_code == 400
    upstream.assert_not_called()

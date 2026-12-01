from flask_restx import reqparse, fields

def define_parameters(api):

    request_parser = reqparse.RequestParser(bundle_errors=True)
    request_parser.add_argument('list', location='json', type=list, required=True)

    metadata_doc_crud_model = api.model('documentos_crud_metadata', {
        'dato_a': fields.String,
        'dato_b': fields.String,
        'dato_n': fields.String
    })

    firmantes_model =api.model('firmantes_info', {
        'nombre': fields.String(required=True),
        'cargo': fields.String,
        'oficina': fields.String,
        'tipoId': fields.String,
        'identificacion': fields.String,
        'orden_campos': fields.List(
            fields.String,
            description='Orden opcional de impresion. Valores sugeridos: nombre, documento, cargo, oficina, tipoId, identificacion'
        ),
    })

    representantes_model =api.model('representantes_info', {
        'nombre': fields.String,
        'cargo': fields.String,
        'oficina': fields.String,
        'tipoId': fields.String,
        'identificacion': fields.String,
        'orden_campos': fields.List(
            fields.String,
            description='Orden opcional de impresion. Valores sugeridos: nombre, documento, cargo, oficina, tipoId, identificacion'
        ),
    })

    upload_model = [api.model('upload_resquest', {
        'IdTipoDocumento': fields.Integer,
        'nombre': fields.String,
        'metadatos': fields.Nested(metadata_doc_crud_model),
        'firmantes': fields.List(fields.Nested(firmantes_model)),
        'representantes': fields.Raw(
            description='Acepta lista de representantes o objeto vacio {} para compatibilidad'
        ),
        'descripcion': fields.String,
        'file': fields.String
    })]

    upload_v2_model = [api.model('upload_v2_request', {
        'IdTipoDocumento': fields.Integer,
        'documento_id': fields.Integer(
            description='Id del documento digital del cliente. Requerido para repositorio_documental diplomas'
        ),
        'repositorio_documental': fields.String(
            description='Repositorio documental lógico. Valores soportados: nuxeo, diplomas'
        ),
        'nombre': fields.String,
        'metadatos': fields.Nested(metadata_doc_crud_model),
        'firmantes': fields.List(fields.Nested(firmantes_model)),
        'representantes': fields.Raw(
            description='Acepta lista de representantes o objeto vacio {} para compatibilidad'
        ),
        'descripcion': fields.String,
        'file': fields.String
    })]

    firma_multiple_model = [api.model('upload_resquest', {
        'IdTipoDocumento': fields.Integer,
        'nombre': fields.String,
        'metadatos': fields.Nested(metadata_doc_crud_model),
        'firmantes': fields.List(fields.Nested(firmantes_model)),
        'representantes': fields.Raw(
            description='Acepta lista de representantes o objeto vacio {} para compatibilidad'
        ),
        'descripcion': fields.String,
        'etapa_firma': fields.Integer,
        'file': fields.String
    })]

    firma_model = [api.model('firma_request',{
        'firma': fields.String,
        'fileUp': fields.Raw(
            description='Acepta string, lista u objeto para compatibilidad con consumidores'
        ),
        'urlFileUp': fields.Raw(
            description='Acepta string, lista u objeto para compatibilidad con consumidores'
        ),
    })]

    qr_verification_model = api.model('qr_verification_request', {
        'solo_metadatos': fields.Boolean(default=False, description='Uso interno de Diplomas: autoriza metadatos sin descargar ni renderizar el PDF'),
        'id_verificacion': fields.String(required=True, description='Identificador cifrado del QR; no es un Bearer de autenticación'),
    })
    
    return {k: v for k, v in vars().items() if not k.startswith('__')}

from django.urls import include, path

from . import views, views_alerta, views_certilap, views_consentimiento, views_entrega_documental, views_huella

app_name = 'rrhh'

urlpatterns = [
    path("certilap/", views_certilap.certilap, name="certilap"),
    path("documentacion-laboral/entregas/contrato/<int:contrato_id>/",
         views_entrega_documental.entrega_contrato, name="entrega_contrato"),
    path("documentacion-laboral/entregas/liquidacion/<int:liquidacion_id>/",
         views_entrega_documental.entrega_liquidacion, name="entrega_liquidacion"),
    path("documentacion-laboral/ejemplares/<int:pk>/",
         views_entrega_documental.descargar_ejemplar_laboral, name="descargar_ejemplar_laboral"),
    path("documentacion-laboral/autorizacion/", views_consentimiento.autorizacion_documental,
         name="autorizacion_documental"),
    path("documentacion-laboral/autorizacion/<int:trabajador_id>/",
         views_consentimiento.historial_autorizacion_documental, name="historial_autorizacion_documental"),
    # Contratos de trabajo
    path(
        "contratos-trabajo/descargar/<int:contrato_id>/",
        views.descargar_contrato,
        name="descargar_contrato",
    ),

    path(
        "contratos-trabajo/unificado/<int:trabajador_id>/",
        views.descargar_contratos_unificados,
        name="descargar_contratos_unificados",
    ),
    path("contratos-trabajo/", views.listar_contratos_admin, name="contratos_trabajo"),
    path("mis-contratos/", views.listar_contratos_usuario, name="mis_contratos"),
    path("contratos-trabajo/crear/", views.crear_contrato, name="crear_contrato"),
    path(
        "contratos-trabajo/editar/<int:contrato_id>/",
        views.editar_contrato,
        name="editar_contrato",
    ),
    path(
        "contratos-trabajo/eliminar/<int:contrato_id>/",
        views.eliminar_contrato,
        name="eliminar_contrato",
    ),
    path(
        "contratos-trabajo/ver/<int:contrato_id>/",
        views.ver_contrato,
        name="ver_contrato",
    ),
    path(
        "contratos/tipos/",
        views.crear_tipo_documento_laboral,
        name="crear_tipo_documento_laboral",
    ),
    # Fichas de ingreso (reutilizando modelo y formulario)
    path(
        "fichas/", views.listar_fichas_ingreso_admin, name="listar_fichas_ingreso_admin"
    ),
    path("fichas/crear/", views.crear_ficha_ingreso, name="crear_ficha"),
    path("fichas/editar/<int:pk>/", views.editar_ficha_ingreso, name="editar_ficha"),
    path(
        "fichas/eliminar/<int:pk>/", views.eliminar_ficha_ingreso, name="eliminar_ficha"
    ),
    # path('fichas/ver/<int:pk>/', views.ver_ficha_ingreso, name='ver_ficha'),
    path(
        "fichas/ingreso/",
        views.listar_fichas_ingreso_usuario,
        name="listar_fichas_ingreso_usuario",
    ),
    path("vacaciones/", views.mis_vacaciones, name="mis_vacaciones"),
    path(
        "vacaciones/editar/<int:pk>/",
        views.editar_solicitud_vacaciones,
        name="editar_solicitud",
    ),
    path(
        "vacaciones/eliminar/<int:pk>/",
        views.eliminar_solicitud_vacaciones,
        name="eliminar_solicitud",
    ),
    # Rutas para revisión por cada rol
    path(
        "vacaciones/revisar/supervisor/",
        views.revisar_solicitudes_supervisor,
        name="revisar_supervisor",
    ),
    path("vacaciones/revisar/pm/", views.revisar_solicitudes_pm, name="revisar_pm"),
    path(
        "vacaciones/revisar/rrhh/", views.revisar_solicitudes_rrhh, name="revisar_rrhh"
    ),
    path(
        "vacaciones/revisar/<int:solicitud_id>/",
        views.revisar_solicitud,
        name="revisar_solicitud",
    ),
    path(
        "vacaciones/todas/",
        views.revisar_todas_vacaciones,
        name="revisar_todas_vacaciones",
    ),
    path(
        "vacaciones/rechazar/",
        views.rechazar_solicitud_vacaciones,
        name="rechazar_solicitud",
    ),
    path(
        "vacaciones/aprobar/supervisor/<int:pk>/",
        views.aprobar_vacacion_supervisor,
        name="aprobar_supervisor",
    ),
    path(
        "vacaciones/aprobar/pm/<int:pk>/", views.aprobar_vacacion_pm, name="aprobar_pm"
    ),
    path(
        "vacaciones/aprobar/rrhh/<int:pk>/",
        views.aprobar_vacacion_rrhh,
        name="aprobar_rrhh",
    ),
    path(
        "vacaciones/eliminar-admin/<int:pk>/",
        views.eliminar_solicitud_vacaciones_admin,
        name="eliminar_solicitud_admin",
    ),
    path(
        "vacaciones/revisar/rrhh/",
        views.revisar_solicitudes_rrhh,
        name="revisar_solicitudes_rrhh",
    ),
    path("documentos/subir/", views.subir_documento_trabajador, name="subir_documento"),
    path(
        "documentos/listado/",
        views.listado_documentos_trabajador,
        name="listado_documentos",
    ),
    path(
        "tipos_documento/crear/",
        views.crear_tipo_documento,
        name="crear_tipo_documento",
    ),
    path(
        "documentos/reemplazar/<int:documento_id>/",
        views.reemplazar_documento,
        name="reemplazar_documento",
    ),
    path(
        "documentos/listado/",
        views.listado_documentos_trabajador,
        name="listado_documentos_trabajador",
    ),
    path(
        "documentos/exportar/",
        views.exportar_documentos_excel,
        name="exportar_documentos_excel",
    ),
    path("mis-documentos/", views.mis_documentos, name="mis_documentos"),
    path(
        "documentos/eliminar/<int:id>/",
        views.eliminar_documento,
        name="eliminar_documento",
    ),
    path(
        "tipos-documento/eliminar/<int:pk>/",
        views.eliminar_tipo_documento,
        name="eliminar_tipo_documento",
    ),
    path(
        "vacaciones/aprobar/rrhh/<int:pk>/",
        views.aprobar_vacacion_rrhh,
        name="aprobar_vacacion_rrhh",
    ),
    path(
        "fichas/pdf/<int:ficha_id>/", views.generar_ficha_pdf, name="ficha_ingreso_pdf"
    ),
    # path('fichas/<int:ficha_id>/firmar-trabajador/',
    # views.firmar_ficha_ingreso_trabajador, name='firmar_ficha_trabajador'),
    path(
        "fichas/<int:ficha_id>/rechazar-pm/",
        views.rechazar_ficha_ingreso_pm,
        name="rechazar_ficha_pm",
    ),
    # path('fichas/<int:ficha_id>/revisar-pm/', views.revisar_ficha_pm, name='revisar_ficha_pm'),
    path(
        "fichas/<int:ficha_id>/firmar-pm/",
        views.firmar_ficha_pm,
        name="firmar_ficha_pm",
    ),
    path(
        "fichas/<int:ficha_id>/rechazar-pm/",
        views.rechazar_ficha_ingreso_pm,
        name="rechazar_ficha_pm",
    ),
    path(
        "fichas/<int:ficha_id>/aprobar/",
        views.aprobar_ficha_ingreso_trabajador,
        name="aprobar_ficha_trabajador",
    ),
    path(
        "fichas/<int:ficha_id>/rechazar/",
        views.rechazar_ficha_ingreso_trabajador,
        name="rechazar_ficha_trabajador",
    ),
    path(
        "fichas/ingreso/",
        views.listar_fichas_ingreso_usuario,
        name="mis_fichas_ingreso",
    ),
    path(
        "fichas/ingreso/firmar/<int:ficha_id>/",
        views.firmar_ficha_ingreso,
        name="firmar_ficha_ingreso",
    ),
    path(
        "fichas/ingreso/rechazar/<int:ficha_id>/",
        views.rechazar_ficha_ingreso,
        name="rechazar_ficha_ingreso",
    ),
    path("firmas/", views.listar_firmas, name="listar_firmas"),
    path("firmas/<int:trabajador_id>/huella/vista-previa/", views_huella.vista_previa_huella, name="vista_previa_huella"),
    path("firmas/<int:trabajador_id>/huella/", views_huella.registrar_huella, name="registrar_huella"),
    path("firmas/eliminar/<int:user_id>/", views.eliminar_firma, name="eliminar_firma"),
    path(
        "registrar-firma/<int:user_id>/",
        views.registrar_firma_admin,
        name="registrar_firma_admin",
    ),
    path(
        "cronograma/<int:usuario_id>/editar/",
        views.editar_cronograma_pago,
        name="editar_cronograma",
    ),
    path("cronograma/ver/", views.ver_cronograma_pago, name="ver_cronograma"),
    path("cronograma/", views.cronograma_pago_admin, name="cronograma_pago_admin"),
    path(
        "fichas/exportar_excel/",
        views.exportar_fichas_ingreso_excel,
        name="exportar_fichas_excel",
    ),
    # path('adelanto/', views.solicitar_adelanto_view, name='solicitar_adelanto'),
    path(
        "adelanto/<int:id>/aprobar-pm/",
        views.aprobar_adelanto_pm,
        name="aprobar_adelanto_pm",
    ),
    path(
        "adelanto/<int:id>/rechazar-pm/",
        views.rechazar_adelanto_pm,
        name="rechazar_adelanto_pm",
    ),
    path(
        "adelanto/<int:id>/aprobar-rrhh/",
        views.aprobar_adelanto_rrhh,
        name="aprobar_adelanto_rrhh",
    ),
    path(
        "adelanto/<int:id>/editar/", views.editar_adelanto_admin, name="editar_adelanto"
    ),
    path(
        "adelanto/<int:id>/eliminar/",
        views.eliminar_adelanto_admin,
        name="eliminar_adelanto",
    ),
    path("adelantos/", views.listar_adelanto_admin, name="listar_adelanto_admin"),
    path(
        "adelantos/usuario/",
        views.listar_adelantos_usuario,
        name="listar_adelantos_usuario",
    ),
    path(
        "adelanto/<int:pk>/eliminar-usuario/",
        views.eliminar_adelanto_usuario,
        name="eliminar_adelanto_usuario",
    ),
    path(
        "adelanto/<int:pk>/editar-usuario/",
        views.editar_adelanto_usuario,
        name="editar_adelanto_usuario",
    ),
    # path('adelanto/', views.solicitar_adelanto_view, name='solicitar_adelanto'),
    path(
        "adelantos/rechazar/rrhh/<int:solicitud_id>/",
        views.rechazar_adelanto_rrhh,
        name="rechazar_adelanto_rrhh",
    ),
    path(
        "adelanto/activar-edicion/<int:id>/",
        views.activar_edicion_rrhh,
        name="activar_edicion_rrhh",
    ),
    path(
        "cron/contratos-por-vencer/",
        views_alerta.cron_contratos_por_vencer,
        name="rrhh_cron_contratos_por_vencer",
    ),
    path(
        "contratos/<int:contrato_id>/toggle-alerta/",
        views.toggle_notificacion_contrato,
        name="toggle_notificacion_contrato",
    ),
]

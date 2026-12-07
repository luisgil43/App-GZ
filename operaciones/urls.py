# operaciones/urls.py

from django.urls import path

from . import views
from . import views_catalogos_sitios
from . import views_entregables, views_fotos
from . import views_fotos as fotos
from . import views_produccion as produc
from . import views_coordinacion, views_resumen, views_tarifas

app_name = 'operaciones'  # <--- ESTA LÍNEA ES OBLIGATORIA PARA USAR NAMESPACES

from . import views_camera
from . import views_permisos_fotos

urlpatterns = [
    path(
        "sitios/catalogos/<str:tipo>/<int:pk>/editar/",
        views_catalogos_sitios.editar_catalogo_sitio,
        name="editar_catalogo_sitio",
    ),

    path(
        "sitios/catalogos/<str:tipo>/crear/",
        views_catalogos_sitios.crear_catalogo_sitio,
        name="crear_catalogo_sitio",
    ),
    path(
        "sitios/<int:pk>/asignar-catalogo/",
        views_catalogos_sitios.asignar_catalogo_sitio,
        name="asignar_catalogo_sitio",
    ),

    path(
        "servicios/<int:pk>/permiso-archivos-evidencias/",
        views_permisos_fotos.configurar_archivos_evidencias,
        name="configurar_archivos_evidencias",
    ),

    path(
        "fotos/asignacion/<int:pk>/camara/",
        views_camera.camera_take,
        name="fotos_camera_take",
    ),
    path("buscar-mi-sitio/", views.buscar_mi_sitio, name="buscar_mi_sitio"),
    path("importar-sitios/", views.importar_sitios_excel, name="importar_sitios"),
    path("listar-sitios/", views.listar_sitios, name="listar_sitios"),
    path("pm/crear/", views.crear_servicio_cotizado, name="crear_servicio_cotizado"),
    path("pm/listar/", views.listar_servicios_pm, name="listar_servicios_pm"),
    path(
        "pm/editar/<int:pk>/",
        views.editar_servicio_cotizado,
        name="editar_servicio_cotizado",
    ),
    path(
        "pm/eliminar/<int:pk>/",
        views.eliminar_servicio_cotizado,
        name="eliminar_servicio_cotizado",
    ),
    path(
        "ajax/obtener-datos-sitio/",
        views.obtener_datos_sitio,
        name="obtener_datos_sitio",
    ),
    path(
        "cotizaciones/<int:pk>/aprobar/",
        views.aprobar_cotizacion,
        name="aprobar_cotizacion",
    ),
    path("pm/importar/", views.importar_cotizaciones, name="importar_cotizaciones"),
    path(
        "supervisor/listar/",
        views.listar_servicios_supervisor,
        name="listar_servicios_supervisor",
    ),
    path(
        "cotizaciones/<int:pk>/asignar/",
        views.asignar_trabajadores,
        name="asignar_cotizacion",
    ),
    path("mis-servicios/", views.mis_servicios_tecnico, name="mis_servicios_tecnico"),
    path(
        "aceptar-servicio/<int:servicio_id>/",
        views.aceptar_servicio,
        name="aceptar_servicio",
    ),
    path(
        "finalizar-servicio/<int:servicio_id>/",
        views.finalizar_servicio,
        name="finalizar_servicio",
    ),
    path(
        "servicios/<int:pk>/rechazar-asignacion/",
        views.rechazar_asignacion,
        name="rechazar_asignacion",
    ),
    path(
        "servicios/<int:pk>/aprobar-asignacion/",
        views.aprobar_asignacion,
        name="aprobar_asignacion",
    ),
    path(
        "servicios/supervisor/exportar/",
        views.exportar_servicios_supervisor,
        name="exportar_servicios_supervisor",
    ),
    path(
        "advertencia-duplicados/",
        views.advertencia_cotizaciones_omitidas,
        name="advertencia_cotizaciones_omitidas",
    ),
    path(
        "servicios/<int:pk>/actualizar-motivo/",
        views.actualizar_motivo_rechazo,
        name="actualizar_motivo_rechazo",
    ),
    path("mis-rendiciones/", views.mis_rendiciones, name="mis_rendiciones"),
    path("aprobar_abono/<int:pk>/", views.aprobar_abono, name="aprobar_abono"),
    path("rechazar_abono/<int:pk>/", views.rechazar_abono, name="rechazar_abono"),
    path(
        "mis-rendiciones/editar/<int:pk>/",
        views.editar_rendicion,
        name="editar_rendicion",
    ),
    path(
        "mis-rendiciones/eliminar/<int:pk>/",
        views.eliminar_rendicion,
        name="eliminar_rendicion",
    ),
    path("rendiciones/", views.vista_rendiciones, name="vista_rendiciones"),
    path(
        "rendiciones/aprobar/<int:pk>/",
        views.aprobar_rendicion,
        name="aprobar_rendicion",
    ),
    path(
        "rendiciones/rechazar/<int:pk>/",
        views.rechazar_rendicion,
        name="rechazar_rendicion",
    ),
    path("validar-rut-ajax/", views.validar_rut_ajax, name="validar_rut_ajax"),
    path(
        "rendiciones/exportar/",
        views.exportar_rendiciones_pm,
        name="exportar_rendiciones_pm",
    ),
    path(
        "mis-rendiciones/exportar/",
        views.exportar_mis_rendiciones,
        name="exportar_mis_rendiciones",
    ),
    path("sitios/<int:pk>/editar/", views.editar_sitio, name="editar_sitio"),
    path("sitios/<int:pk>/eliminar/", views.eliminar_sitio, name="eliminar_sitio"),
    # Supervisor
    path(
        "fotos/servicio/<int:servicio_id>/revisar/",
        fotos.revisar_sesion_fotos,
        name="fotos_revisar_sesion",
    ),
    path("formatos/", views_entregables.formatos_entregables, name="formatos_entregables"),
    path("formatos/<int:formato_id>/ver/", views_entregables.ver_formato_entregable, name="ver_formato_entregable"),
    path("formatos/<int:formato_id>/eliminar/", views_entregables.eliminar_formato_entregable, name="eliminar_formato_entregable"),
    path(
        "formatos/<int:formato_id>/descargar/",
        views_entregables.descargar_formato_entregable,
        name="descargar_formato_entregable",
    ),
    # Requisitos de fotos
    path(
        "entregables/requerimientos/sugerencias/",
        views_entregables.sugerir_requerimientos_entregables,
        name="sugerir_requerimientos_entregables",
    ),
    path(
        "servicios/<int:servicio_id>/entregables/requerimientos/<int:requisito_id>/quitar/",
        views_entregables.quitar_requerimiento_entregable,
        name="quitar_requerimiento_entregable",
    ),
    path(
        "servicios/<int:servicio_id>/entregables/solicitar/",
        views_entregables.solicitar_entregable,
        name="solicitar_entregable",
    ),
    path(
        "servicios/<int:servicio_id>/entregables/solicitados/",
        views_entregables.entregables_del_tecnico,
        name="entregables_del_tecnico",
    ),
    path(
        "servicios/<int:servicio_id>/entregables/solicitados/<int:requisito_id>/adjuntar/",
        views_entregables.entregar_requerimiento,
        name="entregar_requerimiento",
    ),
    path(
        "servicios/<int:servicio_id>/entregables/solicitados/<int:requisito_id>/ejemplo/",
        views_entregables.ejemplo_entregable,
        name="ejemplo_entregable",
    ),
    path(
        "servicios/<int:servicio_id>/entregables/archivo/<int:entregable_id>/quitar/",
        views_entregables.quitar_entrega_tecnico,
        name="quitar_entrega_tecnico",
    ),
    path(
        "servicios/<int:servicio_id>/entregables/archivo/<int:entregable_id>/<str:accion>/",
        views_entregables.abrir_entrega_tecnico,
        name="abrir_entrega_tecnico",
    ),
    path(
        "servicios/<int:servicio_id>/entregables/adjuntar/",
        views_entregables.adjuntar_entregable,
        name="adjuntar_entregable",
    ),
    path(
        "servicios/<int:servicio_id>/entregables/<int:entregable_id>/descargar/",
        views_entregables.descargar_entregable,
        name="descargar_entregable",
    ),
    path(
        "servicios/<int:servicio_id>/entregables/<int:entregable_id>/eliminar/",
        views_entregables.eliminar_entregable,
        name="eliminar_entregable",
    ),
    path(
        "servicios/<int:servicio_id>/entregables/<int:entregable_id>/visualizar/",
        views_entregables.visualizar_entregable,
        name="visualizar_entregable",
    ),
    path(
        "servicios/<int:servicio_id>/fotos/requisitos/",
        fotos.configurar_requisitos,
        name="fotos_configurar_requisitos",
    ),
    path(
        "servicios/<int:servicio_id>/fotos/requisitos/<int:requisito_id>/quitar/",
        fotos.quitar_requerimiento_foto,
        name="fotos_quitar_requerimiento",
    ),
    path(
        "servicios/<int:servicio_id>/fotos/requisitos/importar/",
        fotos.import_requirements_page,
        name="fotos_import_requirements_page",
    ),
    path(
        "servicios/<int:servicio_id>/fotos/requisitos/descargar/<str:ext>/",
        fotos.download_requirements_template,
        name="fotos_download_requirements_template",
    ),
    path(
        "servicios/<int:servicio_id>/fotos/requisitos/importar/submit/",
        fotos.importar_requisitos,
        name="fotos_importar_requisitos",
    ),
    # Atajo desde el servicio para que el técnico entre a su upload
    path(
        "servicios/<int:servicio_id>/fotos/",
        views.ir_a_upload_fotos,
        name="ir_a_upload_fotos",
    ),
    # Upload del técnico
    path("fotos/evidencia/nota/", fotos.editar_nota_evidencia, name="fotos_editar_nota"),
    path(
        "fotos/asignacion/<int:pk>/upload/",
        fotos.upload_evidencias_fotos,
        name="fotos_upload",
    ),
    path(
        "fotos/evidencia/<int:ev_id>/borrar/",
        fotos.borrar_evidencia_foto,
        name="fotos_borrar_evidencia",
    ),
    path(
        "fotos/evidencia/<int:ev_id>/borrar-supervisor/",
        fotos.borrar_evidencia_supervisor,
        name="fotos_borrar_evidencia_supervisor",
    ),
    path(
        "fotos/servicio/<int:servicio_id>/reporte-parcial/",
        views_fotos.generar_reporte_parcial_proyecto,
        name="generar_reporte_parcial_proyecto",
    ),
    path(
        "fotos/servicio/<int:servicio_id>/reporte-final/",
        views_fotos.descargar_reporte_final_proyecto,
        name="descargar_reporte_final_proyecto",
    ),
    path(
        "operaciones/fotos/servicio/<int:servicio_id>/acta/preview/",
        views_fotos.generar_acta_preview,
        name="generar_acta_preview",
    ),
    path(
        "fotos/servicio/<int:servicio_id>/generar-acta/",
        views_fotos.generar_acta_proyecto,
        name="generar_acta_proyecto",
    ),
    path(
        "servicios/<int:pk>/reabrir/", views.reabrir_servicio, name="reabrir_servicio"
    ),
    path(
        "operaciones/fotos/upload-ajax/<int:pk>/",
        views_fotos.upload_evidencias_ajax,
        name="fotos_upload_ajax",
    ),
    path(
        "fotos/asignacion/<int:asig_id>/status/",
        views_fotos.fotos_status_json,
        name="fotos_status_json",
    ),
    path(
        "fotos/evidencia/<int:ev_id>/foto-requerimiento/",
        views_fotos.foto_de_requerimiento,
        name="foto_de_requerimiento",
    ),
    path("fotos/<int:asig_id>/presign/", views_fotos.presign_put, name="fotos_presign"),
    path(
        "fotos/<int:asig_id>/finalize/",
        views_fotos.finalize_upload,
        name="fotos_finalize",
    ),
    path("produccion/coordinacion/", views_coordinacion.revision, name="produccion_coordinacion"),
    path("produccion/mi-coordinacion/", views_coordinacion.mi_produccion, name="mi_coordinacion"),
    path("tarifas/coordinacion/", views_coordinacion.tarifas, name="tarifas_coordinacion"),
    path("produccion/listar/", produc.produccion_admin, name="produccion_admin"),
    path(
        "produccion/exportar/",
        produc.exportar_produccion_admin,
        name="exportar_produccion_admin",
    ),
    path(
        "produccion/pagos/",
        produc.admin_monthly_payments,
        name="produccion_totales_a_pagar",
    ),
    path(
        "produccion/pagos/exportar/",
        produc.exportar_totales_produccion,
        name="exportar_totales_produccion",
    ),
    # Admin mensual
    path(
        "produccion/pagos/",
        produc.admin_monthly_payments,
        name="admin_monthly_payments",
    ),
    path(
        "produccion/pagos/presign/<int:pk>/",
        produc.presign_receipt_monthly,
        name="presign_receipt_monthly",
    ),
    path(
        "produccion/pagos/confirm/<int:pk>/",
        produc.confirm_receipt_monthly,
        name="confirm_receipt_monthly",
    ),
    path(
        "produccion/pagos/unpay/<int:pk>/",
        produc.admin_unpay_monthly,
        name="admin_unpay_monthly",
    ),
    # Usuario mensual
    path(
        "produccion/mis-pagos/",
        produc.user_monthly_payments,
        name="user_monthly_payments",
    ),
    path(
        "produccion/mis-pagos/approve/<int:pk>/",
        produc.user_approve_monthly,
        name="user_approve_monthly",
    ),
    path(
        "produccion/mis-pagos/reject/<int:pk>/",
        produc.user_reject_monthly,
        name="user_reject_monthly",
    ),
    path("produccion/tecnico/", produc.produccion_tecnico, name="produccion_tecnico"),
    path("ajustes/crear/", produc.crear_ajuste, name="crear_ajuste"),
    path(
        "ajustes/<int:pk>/", produc.editar_ajuste, name="editar_ajuste"
    ),  # GET=datos / POST=guardar
    path("ajustes/<int:pk>/eliminar/", produc.eliminar_ajuste, name="eliminar_ajuste"),
    path("produccion/ajustes/nuevo/", produc.ajuste_nuevo, name="ajuste_nuevo"),
    path(
        "pagos/mensuales/<int:pk>/restore/",
        produc.admin_restore_user_pending_monthly,
        name="admin_restore_user_pending_monthly",
    ),
    path(
        "resumen-operativo/", views_resumen.resumen_operativo, name="resumen_operativo"
    ),
    path(
        "resumen-operativo/export/",
        views_resumen.export_resumen_operativo_xlsx,
        name="resumen_operativo_export",
    ),
    path(
        "comparativas/",
        views_resumen.comparativas_productividad,
        name="comparativas_productividad",
    ),
    path(
        "validar-km-servicio-flota-ajax/",
        views.validar_km_servicio_flota_ajax,
        name="validar_km_servicio_flota_ajax",
    ),
    path(
        "sitios/formato-importacion/",
        views.descargar_formato_sitios_excel,
        name="descargar_formato_sitios",
    ),
    path(
        "cotizaciones/accion-masiva/",
        views.accion_masiva_cotizaciones_pm,
        name="accion_masiva_cotizaciones_pm",
    ),
    # ========================================================
    # ADMINISTRACIÓN DE TARIFAS
    # ========================================================
    path(
        "tarifas/",
        views_tarifas.administrar_tarifas,
        name="administrar_tarifas",
    ),
    # Eliminar tarifa individual del sistema anterior
    # Se conserva para no afectar funcionalidades existentes.
    path(
        "tarifas/eliminar/<int:pk>/",
        views_tarifas.eliminar_tarifa,
        name="eliminar_tarifa",
    ),
    # Eliminar tarifa por proyecto, actividad y trabajador
    # Exclusivo para administradores.
    path(
        "tarifas/actividad/eliminar/<int:pk>/",
        views_tarifas.eliminar_tarifa_actividad,
        name="eliminar_tarifa_actividad",
    ),
    path(
        "produccion/pagos-pendientes/exportar-excel/",
        produc.exportar_pagos_pendientes_excel,
        name="exportar_pagos_pendientes_excel",
    ),
    # ========================================================
    # ACTIVAR / DESACTIVAR TARIFA POR ACTIVIDAD
    # ========================================================
    path(
        "tarifas/actividad/estado/<int:pk>/",
        views_tarifas.cambiar_estado_tarifa_actividad,
        name="cambiar_estado_tarifa_actividad",
    ),
    path(
        "cotizaciones/descargar-formato/",
        views.descargar_formato_cotizaciones,
        name="descargar_formato_cotizaciones",
    ),
]

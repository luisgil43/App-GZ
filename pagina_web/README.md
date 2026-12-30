# Web corporativa MILTEL

La aplicación Django usa el mismo proyecto, roles, base de datos y configuración de correo. La web pública comienza en `/web/` y el panel en `/web/gestion/`. El rol existente `facturacion` corresponde a Finanzas. El permiso también reconoce a Admin y al superusuario según las reglas del proyecto.

## Rutas

| Público | Panel |
| --- | --- |
| `/web/`, `/web/nosotros/`, `/web/servicios/` | `/web/gestion/` |
| `/web/aplicaciones/` | `/web/gestion/<módulo>/` |
| `/web/contacto/`, `/web/cotizaciones/` | `/web/gestion/configuracion/`, `/web/gestion/analitica/` |
| `/web/trabaja-con-nosotros/`, `/web/privacidad/` | `/web/gestion/adjuntos/<id>/` |
| `/robots.txt`, `/web/sitemap.xml` | Vista previa y exportación desde cada módulo aplicable |

## Modelos y archivos

`models.py` contiene Imagen, Contenido, Configuracion, Solicitud, Adjunto, Auditoria, Notificacion, IntentoCorreo y Visita. Contenido define publicaciones de portada, información corporativa, servicios, proyectos, clientes, vacantes y privacidad. Las relaciones cubren clientes, servicios, imágenes de portada y galerías. Solicitud contiene los tres flujos de recepción y su historial se registra en Auditoria.

`publica.py`, `administracion.py`, `urls.py`, `forms.py`, `permissions.py`, `middleware.py`, `correos.py` y `errores.py` contienen los flujos web. Las vistas públicas y administrativas tienen plantillas diferenciadas. Para agregar pantallas, sube imágenes a Biblioteca multimedia y selecciónalas en Gestión digital → Miltel → Galería. Los cambios de integración externos a `pagina_web` están en las rutas y configuración Django, el menú administrativo y el archivo de exclusiones Git.

`0001_initial` crea las tablas. `0002_contenido_inicial` y `0003_catalogo_detallado` incorporan contenido confirmado mediante operaciones idempotentes. Las imágenes regionales y las escenas del video de portada son recursos generados. El MP4 de portada se sirve como archivo estático y su versión sin movimiento se carga como WebP. Los logos provienen de los adjuntos. El logo de Grupo Lari está recortado en el archivo recibido y conviene sustituirlo por el original completo mediante el panel.

## Prueba local

Configurar el entorno de desarrollo con SQLite y correo en memoria o consola. Si las variables de los archivos dotenv definen un proveedor real, usar una configuración de prueba que fije `EMAIL_BACKEND` en `django.core.mail.backends.locmem.EmailBackend` después de importar la configuración base. Los archivos cargados en modo DEBUG se escriben en un directorio local excluido del repositorio y fuera de MEDIA_ROOT.

```sh
.venv/bin/python manage.py test pagina_web
.venv/bin/python manage.py makemigrations pagina_web --check --dry-run
.venv/bin/python manage.py migrate pagina_web
.venv/bin/python manage.py runserver
```

Abrir `http://127.0.0.1:8000/web/` y acceder al panel con una cuenta local Admin o Finanzas. Usar datos de prueba en los formularios.

## Publicación posterior

Con autorización, confirmar en el servicio Render existente el plan de migraciones, la ejecución de collectstatic, el origen HTTPS, el acceso al bucket Wasabi existente y la entrega SMTP. Para un dominio corporativo adicional deben configurarse el dominio de Render, hosts permitidos y los orígenes CSRF que correspondan. Validar el texto de privacidad, los plazos de conservación aplicables y los recursos gráficos antes de anunciar la web. No se publicaron portafolios ni ofertas ficticias.

En producción los archivos usan el backend Wasabi existente con claves exclusivas `pagina_web/publico/` y `pagina_web/privado/`. Los adjuntos se entregan por una vista protegida con auditoría. Las pruebas locales no comprueban la conexión real de Wasabi, PostgreSQL ni SMTP.

El envío se intenta tras consolidar el registro y usa el correo ya configurado. Los intentos fallidos quedan disponibles en el panel. El comando de mantenimiento puede procesar avisos pendientes y depurar estadísticas de más de 365 días desde la infraestructura existente.

```sh
python manage.py procesar_web --origen https://app-gz.onrender.com
```

Los nuevos consumos son filas en PostgreSQL, objetos en Wasabi, correo y tráfico HTTP. Las tres imágenes referenciales ocupan aproximadamente 560 KB en total. Las cargas públicas tienen un techo de 21 MiB por petición y una cuota por IP y proceso con la caché local predeterminada. El envío y el acceso a adjuntos ocupan un proceso HTTP mientras se atienden. Verificar los tiempos del proveedor y el consumo bajo carga antes de abrir tráfico público. No se agregaron dependencias, servicios ni planes.

El catálogo público presenta los registros de Servicios marcados como línea comercial. En Proyectos, publica únicamente fichas de trabajos ejecutados con región, fecha, necesidad, alcance, resultado y una fotografía propia autorizada. El acceso público aparecerá al incorporar la primera ficha válida.

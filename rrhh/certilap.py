import logging
from calendar import monthrange
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from PIL import Image, ImageChops

import fitz
from botocore.exceptions import BotoCoreError, ClientError
from cryptography.fernet import InvalidToken
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph

from liquidaciones.models import Liquidacion
from liquidaciones.views import _recuadros_firma
from usuarios.models import FirmaRepresentanteLegal

from .models import EntregaDocumentacionLaboral, RegistroHuellaLaboral
from .views_huella import leer_huella_laboral

logger = logging.getLogger(__name__)
MESES = (
    "", "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)
SELLO = Path(__file__).with_name("assets") / "sello_certilap.png"


def _fecha_larga(dia, mes, anio):
    return f"{dia:02d} de {MESES[mes].capitalize()} de {anio}"


def declaracion_pdf(mes, anio, firma):
    inicio = _fecha_larga(1, mes, anio)
    fin = _fecha_larga(monthrange(anio, mes)[1], mes, anio)
    mes_nombre = MESES[mes].capitalize()
    parrafos = [
        f"En <b>Santiago</b>, a <b>01</b> de <b>{mes_nombre}</b> de <b>{anio}</b>, yo, "
        "<b>Luis Enrique Gil Moya</b> , <b>26.724.679-3</b>,  "
        "declaro que <b>GZ Services and Business</b>, RUT Nº <b>77.084.679-K</b>, en adelante "
        "“la empresa”, no cuenta con trabajadores que presten servicios en forma "
        f"permanente y exclusiva para <b>SITES CHILES.A.,</b> desde <b>{inicio}</b> hasta <b>{fin}</b>, "
        "por lo que no procede que cumpla con el Derecho de Información dispuesto en la <b>Ley 20.123</b> "
        "que “<b>REGULA TRABAJO EN REGIMEN DE SUBCONTRATACION, EL FUNCIONAMIENTO DE LAS "
        "EMPRESAS DE SERVICIOS TRANSITORIOS Y EL CONTRATO DE TRABAJO DE SERVICIOS TRANSITORIOS”.</b>",
        "Sin embargo, al momento en que incorpore trabajadores que presten servicios en régimen "
        "de subcontratación y en forma exclusiva y continua para <b>SITES CHILE S.A,</b> la empresa "
        "dará cumplimiento a este derecho, lo que se traduce en la participación del proceso de certificación.",
    ]
    salida = BytesIO()
    pdf = canvas.Canvas(salida, pagesize=A4)
    pdf.setTitle("Declaración jurada de contratistas SITES")
    ancho, alto = A4
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawCentredString(ancho / 2, alto - 118, "DECLARACIÓN JURADA")
    estilo = ParagraphStyle(
        "Declaracion", fontName="Helvetica", fontSize=10, leading=24, alignment=TA_JUSTIFY,
    )
    margen = 85
    y = alto - 166
    for texto in parrafos:
        parrafo = Paragraph(texto, estilo)
        _, altura = parrafo.wrap(ancho - 2 * margen, y)
        parrafo.drawOn(pdf, margen, y - altura)
        y -= altura + 24

    base = y - 126
    ancho_firma, alto_firma = 176, 100
    x_firma = ancho / 2 - 160
    x_sello = ancho / 2 + 25
    imagen_firma = ImageReader(BytesIO(firma))
    with Image.open(BytesIO(firma)) as imagen:
        visible = Image.new("RGBA", imagen.size, "white")
        visible.alpha_composite(imagen.convert("RGBA"))
        contraste = ImageChops.difference(visible.convert("RGB"), Image.new("RGB", imagen.size, "white"))
        limites = contraste.getbbox()
        if limites:
            escala = min(ancho_firma / imagen.width, alto_firma / imagen.height)
            borde = x_firma + (ancho_firma - imagen.width * escala) / 2 + limites[2] * escala
            x_firma += min(52, max(0, x_sello - 12 - borde))

    pdf.drawImage(imagen_firma, x_firma, base + 8, width=ancho_firma, height=alto_firma,
                  preserveAspectRatio=True, mask="auto")
    pdf.drawImage(str(SELLO), x_sello, base + 7, width=83, height=83,
                  preserveAspectRatio=True, mask="auto")
    pdf.line(ancho / 2 - 115, base, ancho / 2 + 115, base)
    pdf.setFont("Helvetica", 10)
    pdf.drawCentredString(ancho / 2, base - 15, "Firma y Timbre")
    pdf.save()
    return salida.getvalue()


def _leer_archivo(archivo):
    with archivo.open("rb") as entrada:
        return entrada.read()


def _tiene_huella(contenido, documento, huellas_verificadas):
    if sha256(contenido).hexdigest() in huellas_verificadas:
        return True
    # Los ejemplares gráficos anteriores al registro de entrega pueden llevar el sello visible.
    for pagina in documento:
        for etiqueta in pagina.search_for("Huella registrada"):
            for imagen in pagina.get_image_info():
                caja = fitz.Rect(imagen["bbox"])
                if caja.x0 < etiqueta.x1 and caja.x1 > etiqueta.x0 and -2 <= etiqueta.y0 - caja.y1 <= 24:
                    return True
    return False


def _huella_vigente(trabajador_id, titular):
    registro = RegistroHuellaLaboral.objects.filter(
        trabajador_id=trabajador_id, revocado_en__isnull=True, vence_el__gte=timezone.localdate(),
    ).first()
    if not registro:
        raise ValueError(f"falta una huella vigente del {titular}.")
    return leer_huella_laboral(registro)


def _agregar_copia_con_huella(destino, documento, trabajador_id, representante_id):
    if not (settings.RRHH_REGISTRO_HUELLA_HABILITADO and settings.RRHH_AUTORIZACION_DOCUMENTAL_HABILITADA):
        raise ValueError("el registro de huellas está desactivado.")
    huella_trabajador = _huella_vigente(trabajador_id, "trabajador")
    if not representante_id:
        raise ValueError("vincula la cuenta del representante en Firma del representante legal.")
    huella_representante = _huella_vigente(representante_id, "representante legal")

    pagina = documento[-1]
    imagenes = [fitz.Rect(imagen["bbox"]) for imagen in pagina.get_image_info()]
    pendientes = []
    for (zona, huella, etiqueta) in zip(
        _recuadros_firma(pagina),
        (huella_representante, huella_trabajador),
        ("Representante legal", "Trabajador"),
    ):
        marcas = [caja for caja in imagenes if caja.get_area() and (caja & zona).get_area() >= caja.get_area() * 0.8]
        if len(marcas) > 1:
            raise ValueError(f"el PDF ya tiene varias imágenes en la zona de firma de {etiqueta.lower()} y requiere revisión.")

        limite_izquierdo = zona.x0 + zona.width * 0.65 + 3
        if marcas:
            limite_izquierdo = max(limite_izquierdo, marcas[0].x1 + 4)
        espacio = fitz.Rect(limite_izquierdo, zona.y1 - 40, zona.x1, zona.y1 - 10)
        if espacio.width >= 18 and not any(espacio.intersects(caja) for caja in imagenes):
            pagina.insert_image(espacio, stream=huella)
        else:
            pendientes.append((zona.x0, huella, etiqueta))

    if documento.page_count > 1:
        destino.insert_pdf(documento, to_page=documento.page_count - 2)
    caja = pagina.rect
    copia = destino.new_page(width=caja.width, height=caja.height + (76 if pendientes else 24))
    copia.show_pdf_page(fitz.Rect(0, 0, caja.width, caja.height), documento, documento.page_count - 1)
    copia.insert_text(
        (12, caja.height + 14),
        "Copia para Certilap: huellas incorporadas después de la firma.",
        fontsize=8,
    )
    for x, huella, etiqueta in pendientes:
        copia.insert_text((x, caja.height + 28), etiqueta, fontsize=8)
        copia.insert_image(fitz.Rect(x, caja.height + 33, x + 36, caja.height + 70), stream=huella)


def generar_documentos(mes, anio, trabajadores):
    liquidaciones = {
        item.tecnico_id: item for item in Liquidacion.objects.filter(
            mes=mes, año=anio, tecnico__in=trabajadores,
        )
    }
    firma = FirmaRepresentanteLegal.objects.exclude(archivo="").order_by("-fecha_subida", "-pk").first()
    errores = []
    if firma is None:
        errores.append("Falta la firma del representante legal en RR. HH.")
    if not SELLO.is_file():
        errores.append("No está disponible el sello de la empresa.")

    huellas_por_origen = {}
    entregas = EntregaDocumentacionLaboral.objects.filter(
        origen__in=[f"liquidacion:{item.pk}" for item in liquidaciones.values()],
        declaracion_firma__contains="Se incorporó la huella registrada en el registro",
    ).values_list("origen", "trabajador_id", "sha256")
    for origen, trabajador_id, huella in entregas:
        huellas_por_origen.setdefault((origen, trabajador_id), set()).add(huella)

    incluye_copias = False
    with fitz.open() as originales, fitz.open() as comprobantes:
        for trabajador in trabajadores:
            nombre = trabajador.get_full_name() or trabajador.username
            liquidacion = liquidaciones.get(trabajador.pk)
            if liquidacion is None:
                errores.append(f"{nombre}: falta la liquidación del período.")
                continue
            for campo, destino, etiqueta in (
                (liquidacion.archivo_pdf_liquidacion, originales, "liquidación sin firmar"),
                (liquidacion.pdf_firmado if liquidacion.firmada else None, comprobantes, "liquidación firmada"),
            ):
                if not campo:
                    errores.append(f"{nombre}: falta la {etiqueta}.")
                    continue
                try:
                    contenido = _leer_archivo(campo)
                    with fitz.open(stream=contenido, filetype="pdf") as documento:
                        if not documento.is_pdf or documento.needs_pass or not documento.page_count:
                            raise ValueError("PDF inválido o protegido")
                        if destino is comprobantes and not _tiene_huella(
                            contenido, documento, huellas_por_origen.get((f"liquidacion:{liquidacion.pk}", trabajador.pk), ()),
                        ):
                            try:
                                _agregar_copia_con_huella(destino, documento, trabajador.pk, firma.representante_id if firma else None)
                            except ValueError as error:
                                errores.append(f"{nombre}: {error}")
                            except (ValidationError, InvalidToken, BotoCoreError, ClientError, OSError):
                                errores.append(f"{nombre}: no se pudo abrir la huella registrada.")
                            else:
                                incluye_copias = True
                            continue
                        destino.insert_pdf(documento)
                except (OSError, RuntimeError, ValueError, fitz.FileDataError):
                    logger.warning("Certilap no pudo leer un PDF de la liquidación %s", liquidacion.pk, exc_info=True)
                    errores.append(f"{nombre}: no se pudo incorporar la {etiqueta}.")

        if errores:
            return None, errores

        try:
            declaracion = declaracion_pdf(mes, anio, _leer_archivo(firma.archivo))
        except (OSError, RuntimeError, ValueError):
            logger.warning("No se pudo generar la declaración de Certilap", exc_info=True)
            return None, ["No se pudo usar la firma del representante o el sello en la declaración."]

        periodo = f"{anio}-{mes:02d}"
        nombre_comprobantes = (
            "Liquidaciones con huella para Certilap" if incluye_copias else "Comprobantes firmados con huella"
        )
        return {
            f"Liquidaciones sin firmar {periodo}.pdf": originales.tobytes(garbage=3, deflate=True),
            f"{nombre_comprobantes} {periodo}.pdf": comprobantes.tobytes(garbage=3, deflate=True),
            f"Declaracion jurada SITES {periodo}.pdf": declaracion,
        }, []

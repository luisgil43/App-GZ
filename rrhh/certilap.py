import logging
from calendar import monthrange
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import SpooledTemporaryFile
from zipfile import ZIP_STORED, ZipFile

import fitz
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph

from liquidaciones.models import Liquidacion
from usuarios.models import FirmaRepresentanteLegal

from .models import EntregaDocumentacionLaboral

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
    pdf.drawImage(ImageReader(BytesIO(firma)), ancho / 2 - 160, base + 8, width=176, height=100,
                  preserveAspectRatio=True, mask="auto")
    pdf.drawImage(str(SELLO), ancho / 2 + 25, base + 7, width=83, height=83,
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


def generar_paquete(mes, anio, trabajadores):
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
                            errores.append(f"{nombre}: el comprobante firmado no tiene huella verificable.")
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
        salida = SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
        try:
            with ZipFile(salida, "w", compression=ZIP_STORED) as paquete:
                paquete.writestr(f"Liquidaciones sin firmar {periodo}.pdf", originales.tobytes(garbage=3, deflate=True))
                paquete.writestr(f"Comprobantes firmados con huella {periodo}.pdf", comprobantes.tobytes(garbage=3, deflate=True))
                paquete.writestr(f"Declaracion jurada SITES {periodo}.pdf", declaracion)
        except Exception:
            salida.close()
            raise
        salida.seek(0)
        return salida, []

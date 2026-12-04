(() => {
  const form = document.getElementById("generar-acta-pdf");
  const estado = document.getElementById("estado-generar-acta");
  if (!form || !estado) return;

  const boton = form.querySelector("button");
  form.addEventListener("submit", async (evento) => {
    evento.preventDefault();
    if (boton.disabled) return;
    boton.disabled = true;
    boton.textContent = "Generando acta…";
    estado.hidden = true;

    try {
      const respuesta = await fetch(form.action, {
        method: "POST",
        headers: { Accept: "application/json" },
        body: new FormData(form),
      });
      const datos = await respuesta.json();
      if (!respuesta.ok || !datos.descarga) {
        estado.textContent = datos.error || "No se pudo generar el acta. Intenta nuevamente.";
        estado.hidden = false;
        return;
      }

      const enlace = document.createElement("a");
      enlace.href = datos.descarga;
      enlace.className = boton.className;
      enlace.textContent = "Descargar acta PDF";
      form.replaceWith(enlace);
      enlace.focus();
      enlace.click();
    } catch {
      estado.textContent = "No se pudo generar el acta. Intenta nuevamente.";
      estado.hidden = false;
    } finally {
      boton.disabled = false;
      boton.textContent = "Generar acta PDF";
    }
  });
})();

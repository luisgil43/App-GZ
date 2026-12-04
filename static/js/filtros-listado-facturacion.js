(function () {
  const form = document.getElementById("form-filtros");
  const filas = document.getElementById("listado-resultados");
  const paginacion = document.getElementById("listado-paginacion");
  const estado = document.getElementById("listado-estado-filtro");
  const cantidad = document.getElementById("cantidad");
  let espera;
  let solicitud;

  function cancelarPendientes() {
    clearTimeout(espera);
    solicitud?.abort();
  }

  async function actualizar() {
    cancelarPendientes();
    const actual = new AbortController();
    solicitud = actual;
    const url = new URL(form.action);
    const filtros = new FormData(form);
    filtros.set("cantidad", cantidad.value);
    url.search = new URLSearchParams(filtros);
    estado.textContent = "";

    try {
      const respuesta = await fetch(url, {signal: actual.signal});
      if (!respuesta.ok) throw new Error("No se pudo actualizar la lista.");
      const html = new DOMParser().parseFromString(await respuesta.text(), "text/html");
      if (actual.signal.aborted) return;
      const nuevasFilas = html.getElementById(filas.id);
      const nuevaPaginacion = html.getElementById(paginacion.id);
      if (!nuevasFilas || !nuevaPaginacion) throw new Error("No se pudo actualizar la lista.");

      filas.replaceChildren(...nuevasFilas.children);
      paginacion.replaceChildren(...nuevaPaginacion.children);
      const exportar = document.getElementById("exportar-listado-filtrado");
      const nuevoExportar = html.getElementById("exportar-listado-filtrado");
      if (exportar && nuevoExportar) exportar.href = nuevoExportar.getAttribute("href");
      history.replaceState(history.state, "", url);
      filas.dispatchEvent(new Event("listado:actualizado", {bubbles: true}));
    } catch (error) {
      if (!actual.signal.aborted) estado.textContent = "No se pudo actualizar la lista. Pulsa Enter para reintentar.";
    }
  }

  form.addEventListener("input", (evento) => {
    if (!evento.target.matches('input[type="text"]') || evento.isComposing) return;
    cancelarPendientes();
    espera = setTimeout(actualizar, 450);
  });
  form.addEventListener("compositionstart", cancelarPendientes);
  form.addEventListener("compositionend", () => {
    cancelarPendientes();
    espera = setTimeout(actualizar, 450);
  });
  form.addEventListener("change", (evento) => {
    if (evento.target.matches("select")) actualizar();
  });
  form.addEventListener("keydown", (evento) => {
    if (evento.key !== "Enter" || evento.isComposing || !evento.target.matches('input[type="text"]')) return;
    evento.preventDefault();
    actualizar();
  });
  form.addEventListener("submit", (evento) => {
    evento.preventDefault();
    actualizar();
  });
  cantidad.form.addEventListener("submit", (evento) => {
    evento.preventDefault();
    actualizar();
  });
})();

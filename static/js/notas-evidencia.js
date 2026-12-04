(() => {
  function cerrar(editor) {
    editor.querySelector("[data-form-nota]").hidden = true;
    editor.querySelector("[data-texto-nota]").hidden = false;
  }

  window.actualizarNotaEvidencia = (editor, id, nota, editable) => {
    const formulario = editor.querySelector("[data-form-nota]");
    const foto = formulario.elements.namedItem("foto_id");
    if (foto.value !== String(id ?? "") || !editable) cerrar(editor);
    foto.value = id ?? "";
    editor.querySelector("[data-editar-nota]").hidden = !editable;
    editor.querySelector("[data-texto-nota]").textContent = nota || "";
    editor.hidden = !nota && !editable;
  };

  document.addEventListener("click", (evento) => {
    const boton = evento.target.closest("[data-editar-nota], [data-cancelar-nota]");
    if (!boton) return;
    const editor = boton.closest("[data-nota-evidencia]");
    const estado = editor.querySelector("[data-estado-nota]");
    estado.textContent = "";
    if (boton.matches("[data-cancelar-nota]")) {
      cerrar(editor);
      editor.querySelector("[data-editar-nota]").focus();
      return;
    }
    const formulario = editor.querySelector("[data-form-nota]");
    const texto = editor.querySelector("[data-texto-nota]");
    const campo = formulario.elements.namedItem("nota");
    if (formulario.hidden) campo.value = texto.textContent;
    texto.hidden = true;
    formulario.hidden = false;
    campo.focus();
  });

  document.addEventListener("submit", async (evento) => {
    const formulario = evento.target.closest("[data-form-nota]");
    if (!formulario) return;
    evento.preventDefault();
    const guardar = formulario.querySelector('button[type="submit"]');
    if (guardar.disabled) return;
    const editor = formulario.closest("[data-nota-evidencia]");
    const estado = editor.querySelector("[data-estado-nota]");
    const datos = new FormData(formulario);
    const fotoId = datos.get("foto_id");
    guardar.disabled = true;
    estado.textContent = "Guardando…";
    try {
      const respuesta = await fetch(formulario.action, {
        method: "POST",
        body: datos,
        headers: { Accept: "application/json" },
      });
      const resultado = await respuesta.json();
      if (!respuesta.ok) throw new Error(resultado.error || "No se pudo guardar la nota.");
      document.querySelectorAll("[data-nota-evidencia]").forEach((otroEditor) => {
        const otroFormulario = otroEditor.querySelector("[data-form-nota]");
        if (otroFormulario.elements.namedItem("foto_id").value !== fotoId) return;
        const editable = !otroEditor.querySelector("[data-editar-nota]").hidden;
        window.actualizarNotaEvidencia(otroEditor, fotoId, resultado.nota, editable);
        cerrar(otroEditor);
      });
      estado.textContent = "Nota guardada.";
      editor.querySelector("[data-editar-nota]").focus();
    } catch (error) {
      estado.textContent = error instanceof SyntaxError ? "No se pudo guardar la nota." : error.message;
    } finally {
      guardar.disabled = false;
    }
  });
})();

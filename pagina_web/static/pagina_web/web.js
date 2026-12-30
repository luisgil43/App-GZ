const toggle = document.querySelector('.menu-toggle');
if (toggle) {
  toggle.hidden = false;
  document.documentElement.classList.add('js');
  toggle.addEventListener('click', () => {
    toggle.setAttribute('aria-expanded', String(toggle.getAttribute('aria-expanded') !== 'true'));
  });
}
const videoPortada = document.querySelector('[data-video-portada]');
const controlVideo = document.querySelector('[data-control-video]');

if (videoPortada && controlVideo) {
  const reducirMovimiento = matchMedia('(prefers-reduced-motion: reduce)');
  let quiereReproducir = !reducirMovimiento.matches && !navigator.connection?.saveData;
  let visible = false;
  controlVideo.hidden = false;
  const icono = controlVideo.querySelector('span');

  function actualizarControl(reproduciendo) {
    icono.textContent = reproduciendo ? 'Ⅱ' : '▶';
    controlVideo.setAttribute('aria-label', reproduciendo ? 'Pausar video de portada' : 'Reproducir video de portada');
  }

  async function sincronizarVideo() {
    if (!visible || !quiereReproducir || document.hidden) {
      videoPortada.pause();
      return;
    }
    if (!videoPortada.hasAttribute('src')) {
      videoPortada.src = videoPortada.dataset.src;
    }
    try {
      await videoPortada.play();
    } catch (error) {
      if (error.name === 'AbortError') return;
      quiereReproducir = false;
      actualizarControl(false);
    }
  }

  videoPortada.addEventListener('playing', () => {
    videoPortada.classList.add('video-visible');
    actualizarControl(true);
  });
  videoPortada.addEventListener('pause', () => {
    actualizarControl(false);
  });
  videoPortada.addEventListener('error', () => {
    videoPortada.classList.remove('video-visible');
    controlVideo.hidden = true;
  });
  controlVideo.addEventListener('click', () => {
    quiereReproducir = videoPortada.paused;
    sincronizarVideo();
  });
  reducirMovimiento.addEventListener('change', () => {
    if (reducirMovimiento.matches) {
      quiereReproducir = false;
      sincronizarVideo();
    }
  });
  document.addEventListener('visibilitychange', sincronizarVideo);
  if ('IntersectionObserver' in window) {
    const observer = new IntersectionObserver(([entrada]) => {
      visible = entrada.isIntersecting;
      sincronizarVideo();
    });
    observer.observe(videoPortada);
  } else {
    visible = true;
    sincronizarVideo();
  }
}

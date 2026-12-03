const mapaVyroby = document.getElementById('mapa-vyroby');

if (mapaVyroby) {
  let stavyDetailu = [];
  let posuny = [];

  mapaVyroby.addEventListener('htmx:beforeSwap', (event) => {
    if (event.detail.target !== mapaVyroby) return;
    stavyDetailu = Array.from(mapaVyroby.querySelectorAll('details[id]'), (detail) => [detail.id, detail.open]);
    posuny = Array.from(mapaVyroby.querySelectorAll('[data-mapa-scroll]'), (oblast) => [
      oblast.id, oblast.scrollLeft, oblast.scrollTop,
    ]);
  });

  mapaVyroby.addEventListener('htmx:afterSwap', (event) => {
    if (event.detail.target !== mapaVyroby) return;
    for (const [id, otevreno] of stavyDetailu) {
      const detail = document.getElementById(id);
      if (detail) detail.open = otevreno;
    }
    for (const [id, vlevo, nahore] of posuny) {
      const oblast = document.getElementById(id);
      if (oblast) oblast.scrollTo(vlevo, nahore);
    }
  });
}

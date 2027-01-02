/* Cosmos Week, navegação moderna (dez/2026)
   Melhorias progressivas sobre o app.js existente: sombra do cabeçalho ao
   rolar, link ativo pela rota, fechar o menu mobile com Esc ou ao navegar
   e botão voltar ao topo. Sem dependências. */
(function () {
  'use strict';

  var header = document.querySelector('.site-header');
  var reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function onScroll() {
    if (header) header.classList.toggle('cw-scrolled', window.scrollY > 8);
    if (toTop) toTop.classList.toggle('cw-visible', window.scrollY > 700);
  }

  /* Link ativo conforme a rota atual */
  var path = window.location.pathname;
  // A coleção autoral é editorial própria, não parte do feed de notícias.
  var categories = document.getElementById('catbarInner');
  if (categories && !categories.querySelector('.editorial-tab')) {
    var all = categories.querySelector('[data-cat="all"]');
    if (all) {
      var originalTab = document.createElement('button');
      originalTab.className = 'cat-pill editorial-tab';
      originalTab.type = 'button';
      originalTab.dataset.cat = 'Autorais';
      originalTab.setAttribute('aria-pressed', 'false');
      originalTab.addEventListener('click', function () { setCategory('Autorais', originalTab); });
      originalTab.textContent = document.documentElement.lang.indexOf('en') === 0 ? 'Originals (PT)' : 'Autorais';
      originalTab.setAttribute('aria-label', 'Matérias autorais');
      all.insertAdjacentElement('afterend', originalTab);
    }
  }
  if (categories && !document.querySelector('link[href*="/assets/css/author-editorial.css"]')) {
    var authorStyles = document.createElement('link');
    authorStyles.rel = 'stylesheet';
    authorStyles.href = '/assets/css/author-editorial.css?v=20270101-4';
    document.head.appendChild(authorStyles);
  }

  document.querySelectorAll('.main-nav .nav-link[href]').forEach(function (link) {
    var href = link.getAttribute('href');
    if (!href || href.charAt(0) !== '/') return;
    var isHome = href === '/' && (path === '/' || path === '/en/' || path === '/index.html');
    var isSection = href !== '/' && path.indexOf(href) === 0;
    if (isHome || isSection) link.setAttribute('aria-current', 'page');
  });

  /* Menu mobile: Esc fecha e devolve o foco ao botão */
  var toggle = document.getElementById('mobileNavToggle');
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && document.body.classList.contains('nav-open')) {
      document.body.classList.remove('nav-open');
      if (toggle) {
        toggle.setAttribute('aria-expanded', 'false');
        toggle.focus();
      }
    }
  });

  /* Botão voltar ao topo */
  var toTop = document.createElement('button');
  toTop.type = 'button';
  toTop.className = 'cw-to-top';
  toTop.setAttribute('aria-label', document.documentElement.lang === 'en' ? 'Back to top' : 'Voltar ao topo');
  toTop.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5"/><path d="m5 12 7-7 7 7"/></svg>';
  toTop.addEventListener('click', function () {
    window.scrollTo({ top: 0, behavior: reduceMotion ? 'auto' : 'smooth' });
  });
  document.body.appendChild(toTop);

  window.addEventListener('scroll', onScroll, { passive: true });
  onScroll();
})();

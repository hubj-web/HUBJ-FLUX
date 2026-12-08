/* Mentor flutuante do HUB-J FLUX: painel que sobe em cima da tela atual, pontinho laranja e balão discreto. */
(function () {
  var botao = document.getElementById('mentor-botao');
  if (!botao) return;
  var painel = document.getElementById('mentor-painel'), veu = document.getElementById('mentor-veu'), balao = document.getElementById('mentor-balao');
  var caminho = location.pathname + location.search, aberto = false, tempoBalao = null;

  function post(url, dados) {
    return fetch(url, { method: 'POST', body: new URLSearchParams(dados), credentials: 'same-origin' }).then(function (r) { return r.json(); });
  }
  function esconderBalao(marcar) {
    if (tempoBalao) { clearTimeout(tempoBalao); tempoBalao = null; }
    balao.hidden = true;
  }
  function mostrarBalao(texto) {
    balao.querySelector('.mb-texto').textContent = texto;
    balao.hidden = false;
    tempoBalao = setTimeout(function () { esconderBalao(); }, 9000);
  }
  function carregarSinal() {
    var chave = 'mentor-sinal:' + caminho, agora = Date.now(), cache = null;
    try { cache = JSON.parse(sessionStorage.getItem(chave) || 'null'); } catch (e) {}
    if (cache && agora - cache.t < 180000) { botao.classList.toggle('mentor-ponto', !!cache.ponto); return; }
    fetch('/mentor/sinal?caminho=' + encodeURIComponent(caminho), { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        botao.classList.toggle('mentor-ponto', !!d.ponto);
        try { sessionStorage.setItem(chave, JSON.stringify({ t: agora, ponto: d.ponto })); } catch (e) {}
        if (d.balao && !aberto) mostrarBalao(d.balao.texto);
      }).catch(function () {});
  }
  function abrir() {
    aberto = true; esconderBalao();
    painel.innerHTML = '<div class="mp-carregando">Abrindo…</div>';
    painel.classList.add('aberto'); veu.classList.add('aberto'); painel.setAttribute('aria-hidden', 'false');
    fetch('/mentor/painel?caminho=' + encodeURIComponent(caminho), { credentials: 'same-origin' })
      .then(function (r) { if (!r.ok) throw 0; return r.text(); })
      .then(function (h) { painel.innerHTML = h; botao.classList.remove('mentor-novo'); })
      .catch(function () { painel.innerHTML = '<div class="mp-carregando">Não consegui abrir o Mentor agora. <a href="/mentor/">Abrir a tela completa</a></div>'; });
  }
  function fechar() {
    aberto = false; painel.classList.remove('aberto'); veu.classList.remove('aberto'); painel.setAttribute('aria-hidden', 'true');
  }
  function bolha(classe, texto, html) {
    var chat = document.getElementById('mentor-chat'), d = document.createElement('div');
    d.className = 'bolha ' + classe; if (html) d.innerHTML = html; else d.textContent = texto;
    chat.appendChild(d); d.scrollIntoView({ block: 'end', behavior: 'smooth' }); return d;
  }
  function perguntar(texto) {
    texto = (texto || '').trim(); if (texto.length < 3) return;
    bolha('bolha-user', texto);
    var espera = bolha('bolha-ia', 'Pensando…'); espera.classList.add('mp-pensando');
    var f = document.getElementById('mentor-form'); if (f) f.pergunta.value = '';
    post('/mentor/api/perguntar', { pergunta: texto, caminho: caminho }).then(function (d) {
      espera.classList.remove('mp-pensando');
      if (!d.ok) { espera.className = 'bolha bolha-ia mp-erro'; espera.textContent = d.erro; if (f) f.pergunta.value = texto; return; }
      espera.classList.add('md'); espera.innerHTML = d.html;
      if (d.acao) { var a = document.createElement('a'); a.href = d.acao.url; a.className = 'btn btn-primary mp-acao'; a.textContent = d.acao.rotulo; espera.appendChild(a); }
      espera.scrollIntoView({ block: 'end', behavior: 'smooth' });
    }).catch(function () { espera.classList.remove('mp-pensando'); espera.className = 'bolha bolha-ia mp-erro'; espera.textContent = 'Não consegui falar com o Mentor agora. Tente de novo.'; });
  }

  botao.addEventListener('click', function (e) { e.preventDefault(); aberto ? fechar() : abrir(); });
  veu.addEventListener('click', fechar);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && aberto) fechar(); });
  balao.addEventListener('click', function (e) {
    if (e.target.closest('.mb-fechar')) { esconderBalao(); return; }
    abrir();
  });
  painel.addEventListener('click', function (e) {
    if (e.target.closest('[data-mentor-fechar]')) { fechar(); return; }
    var chip = e.target.closest('[data-mentor-pergunta]'); if (chip) { perguntar(chip.getAttribute('data-mentor-pergunta')); return; }
    var av = e.target.closest('[data-mentor-avisos]');
    if (av) { post('/mentor/avisos', { ligado: av.getAttribute('data-mentor-avisos') }).then(function () { try { sessionStorage.clear(); } catch (x) {} botao.classList.remove('mentor-ponto'); abrir(); }); }
  });
  painel.addEventListener('submit', function (e) {
    if (e.target.id === 'mentor-form') { e.preventDefault(); perguntar(e.target.pergunta.value); return; }
    var msg = e.target.getAttribute && e.target.getAttribute('data-confirmar');
    if (msg && !window.confirm(msg)) e.preventDefault();
  });
  carregarSinal();
})();

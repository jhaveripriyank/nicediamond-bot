/*
 * Nice Diamonds inventory chat widget. One <script> tag, no dependencies.
 *   <script src="https://YOUR-SERVER/widget.js" defer></script>
 * Optional attributes on the tag:  data-api="https://YOUR-SERVER"  data-title="Diamond Assistant"
 * Rendered inside a Shadow DOM, so the host site's CSS cannot affect it (and vice versa).
 */
(function () {
  if (window.__ndChat) return;
  window.__ndChat = true;

  var script = document.currentScript || document.querySelector('script[src*="widget.js"]');
  var API = (script && script.getAttribute('data-api')) || (script ? new URL(script.src).origin : '');
  var TITLE = (script && script.getAttribute('data-title')) || 'Diamond Assistant';
  // Set by your website for logged-in users only. The chatbot refuses requests without a valid token.
  var TOKEN = (script && script.getAttribute('data-token')) || '';
  var SUGGESTIONS = [
    '1ct+ pear diamonds, D-F color',
    'Fancy vivid pinks under $5,000',
    'Show me unusual shapes',
    'Matched pairs for earrings'
  ];

  var history = []; // {role, content} text only
  var busy = false;

  var host = document.createElement('div');
  host.id = 'nd-chat-host';
  document.body.appendChild(host);
  var root = host.attachShadow({ mode: 'open' });

  root.innerHTML = '\
<style>\
:host{all:initial}\
*{box-sizing:border-box}\
.nd{--ink:#16202f;--ink2:#3b4658;--mute:#6b7585;--line:#e4e7ec;--bg:#fff;--soft:#f5f6f8;--gold:#b08a3e;--goldbg:#f8f1e0;\
 font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;color:var(--ink)}\
.fab{position:fixed;right:20px;bottom:20px;z-index:2147483000;display:flex;align-items:center;gap:8px;border:0;cursor:pointer;\
 background:var(--ink);color:#fff;padding:13px 18px;border-radius:999px;font-family:inherit;font-weight:600;font-size:14px;box-shadow:0 6px 24px rgba(10,20,40,.3)}\
.fab:hover{background:#0d1522}.fab:focus-visible,.send:focus-visible,.chip:focus-visible,textarea:focus-visible,.x:focus-visible,.btn:focus-visible{outline:2px solid var(--gold);outline-offset:2px}\
.fab svg{width:18px;height:18px}\
.panel{position:fixed;right:20px;bottom:20px;z-index:2147483001;width:400px;max-width:calc(100vw - 24px);height:640px;max-height:calc(100vh - 40px);\
 background:var(--bg);border-radius:16px;box-shadow:0 12px 48px rgba(10,20,40,.28);display:none;flex-direction:column;overflow:hidden;border:1px solid var(--line)}\
.panel.open{display:flex}\
@media(min-width:521px){.panel.big{width:min(760px,calc(100vw - 40px));height:min(88vh,920px)}}\
.hd{background:var(--ink);color:#fff;padding:14px 16px;display:flex;align-items:center;justify-content:space-between}\
.hd b{font-size:15px;letter-spacing:.2px}.hd small{display:block;opacity:.7;font-size:12px;margin-top:1px}\
.x{background:none;border:0;color:#fff;font-size:22px;line-height:1;cursor:pointer;padding:4px 8px;border-radius:6px}\
.x:hover{background:rgba(255,255,255,.12)}\
.log{flex:1;overflow-y:auto;padding:14px;background:var(--soft);display:flex;flex-direction:column;gap:10px}\
.log>*{flex-shrink:0}\
.m{max-width:88%;padding:9px 12px;border-radius:14px;white-space:normal;word-wrap:break-word}\
.m.bot{background:#fff;border:1px solid var(--line);align-self:flex-start;border-bottom-left-radius:4px}\
.m.me{background:var(--ink);color:#fff;align-self:flex-end;border-bottom-right-radius:4px}\
.m.err{background:#fdecec;border:1px solid #f3c1c1;color:#7a1f1f;align-self:flex-start}\
.dots{display:inline-flex;gap:4px;padding:3px 0}.dots i{width:6px;height:6px;border-radius:50%;background:var(--mute);animation:b 1s infinite}\
.dots i:nth-child(2){animation-delay:.15s}.dots i:nth-child(3){animation-delay:.3s}\
@keyframes b{0%,60%,100%{opacity:.25;transform:translateY(0)}30%{opacity:1;transform:translateY(-3px)}}\
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:2px}\
.chip{border:1px solid var(--line);background:#fff;color:var(--ink2);padding:6px 10px;border-radius:999px;font-family:inherit;font-size:13px;cursor:pointer}\
.chip:hover{border-color:var(--gold);color:var(--ink)}\
.strip{position:relative;align-self:stretch;min-width:0}\
.arr{position:absolute;top:50%;transform:translateY(-50%);z-index:2;width:34px;height:34px;border-radius:50%;border:1px solid var(--line);background:#fff;color:var(--ink);box-shadow:0 2px 8px rgba(10,20,40,.18);cursor:pointer;font-size:22px;line-height:1;display:flex;align-items:center;justify-content:center;padding:0}\
.arr:hover{border-color:var(--gold)}.arr.l{left:-6px}.arr.r{right:-6px}\
.cards{display:flex;gap:10px;overflow-x:auto;padding:2px 2px 8px;scroll-snap-type:x proximity;margin:0 -4px}\
.card{flex:0 0 220px;scroll-snap-align:start;background:#fff;border:1px solid var(--line);border-radius:12px;overflow:hidden;display:flex;flex-direction:column}\
.img{height:130px;background:#eceef2 center/cover no-repeat;display:flex;align-items:center;justify-content:center;color:var(--mute);font-size:12px}\
a.img{display:flex;text-decoration:none;cursor:zoom-in}\
.vid{position:relative;aspect-ratio:16/9;background:#000}.vid iframe{position:absolute;inset:0;width:100%;height:100%;border:0}\
.cb{padding:10px 11px;display:flex;flex-direction:column;gap:4px;flex:1}\
.t{font-weight:650}.s{color:var(--ink2);font-size:13px}.n{color:var(--mute);font-size:12px;max-height:2.9em;overflow:hidden}\
.pr{font-weight:700;font-size:16px;margin-top:2px}.pr small{font-weight:400;color:var(--mute);font-size:12px}\
.bd{display:flex;flex-wrap:wrap;gap:4px}.b{font-size:11px;padding:2px 7px;border-radius:999px;background:var(--soft);color:var(--ink2);border:1px solid var(--line)}\
.b.w{background:var(--goldbg);border-color:#e7d6a8;color:#6a4f12}\
.act{display:flex;gap:6px;margin-top:6px;flex-wrap:wrap}\
.btn{font-family:inherit;font-weight:600;font-size:12px;border:1px solid var(--ink);background:var(--ink);color:#fff;padding:6px 10px;border-radius:8px;cursor:pointer;text-decoration:none}\
.btn.alt{background:#fff;color:var(--ink)}.btn.hold{background:var(--gold);border-color:var(--gold)}.btn:hover{opacity:.88}\
.ft{border-top:1px solid var(--line);background:#fff;padding:10px}\
form{display:flex;gap:8px;align-items:flex-end}\
textarea{flex:1;resize:none;border:1px solid var(--line);border-radius:10px;padding:9px 11px;font-family:inherit;font-size:14px;line-height:1.35;color:var(--ink);max-height:96px;min-height:40px}\
.send{border:0;background:var(--gold);color:#fff;width:42px;height:40px;border-radius:10px;cursor:pointer;font-size:18px}\
.send:disabled{opacity:.45;cursor:default}\
.note{font-size:11px;color:var(--mute);text-align:center;margin-top:6px}\
.hi{border:1px solid var(--line);border-radius:8px;padding:7px 9px;font-family:inherit;font-size:14px;color:var(--ink);background:#fff}\
@media(max-width:520px){.panel{right:0;bottom:0;width:100vw;max-width:100vw;height:100dvh;max-height:100dvh;border-radius:0}}\
@media(prefers-reduced-motion:reduce){.dots i{animation:none}}\
</style>\
<div class="nd">\
 <button class="fab" aria-label="Open diamond inventory chat"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M6 3h12l4 6-10 12L2 9z"/><path d="M2 9h20M9 3 7 9l5 12 5-12-2-6"/></svg>Ask about inventory</button>\
 <section class="panel" role="dialog" aria-label="Diamond inventory chat">\
  <div class="hd"><div><b></b><small>Search our live inventory</small></div><div><button class="x exp" aria-label="Expand chat" title="Expand">&#x2922;</button><button class="x" aria-label="Close chat">&times;</button></div></div>\
  <div class="log" role="log" aria-live="polite"></div>\
  <div class="ft"><form><textarea rows="1" maxlength="1000" aria-label="Your message" placeholder="e.g. 2ct oval, G-H, VS2 or better"></textarea><button class="send" aria-label="Send">&#10148;</button></form>\
  <div class="note">Availability and prices are subject to confirmation by our team.</div></div>\
 </section>\
</div>';

  var $ = function (s) { return root.querySelector(s); };
  var fab = $('.fab'), panel = $('.panel'), log = $('.log'), ta = $('textarea'), send = $('.send'), form = $('form');
  $('.hd b').textContent = TITLE;

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function md(s) { // escape first, then allow **bold** and line breaks only
    return esc(s).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/\n/g, '<br>');
  }
  function safeUrl(u) { return /^https?:\/\//i.test(u || '') ? u : ''; }
  function watchUrl(u) { return safeUrl(u).replace('/embed/', '/watch?v='); }
  function money(n) {
    return n == null ? '' : '$' + Number(n).toLocaleString('en-US', { maximumFractionDigits: n >= 100 ? 0 : 2 });
  }
  function scroll() { log.scrollTop = log.scrollHeight; }

  function addMsg(text, cls) {
    var d = document.createElement('div');
    d.className = 'm ' + cls;
    d.innerHTML = cls === 'bot' ? md(text) : esc(text);
    log.appendChild(d); scroll(); return d;
  }

  function holdStock(stock, btn) {
    btn.disabled = true;
    btn.textContent = 'Requesting...';
    submitHold(stock, {}, btn, null);
  }

  function submitHold(stock, details, btn, box) {
    var headers = { 'Content-Type': 'application/json' };
    if (TOKEN) headers['Authorization'] = 'Bearer ' + TOKEN;
    var body = Object.assign({ stock_number: stock }, details);
    fetch(API + '/api/hold', { method: 'POST', headers: headers, body: JSON.stringify(body) })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) { return { ok: r.ok, j: j }; });
      })
      .then(function (res) {
        var j = res.j, detail = j.detail;
        if (res.ok) {
          if (box) box.remove();
          btn.disabled = true;
          btn.textContent = 'Hold requested';
          addMsg(j.message, 'bot');
          return;
        }
        if (box) { var sb = box.querySelector('button'); if (sb) sb.disabled = false; }
        if (detail && detail.code === 'need_details' && !box) {
          btn.disabled = false; btn.textContent = 'Hold';
          askHoldDetails(stock, btn);
          return;
        }
        var msg = typeof detail === 'string' ? detail : ((detail && detail.message) || 'Could not send the hold request. Please try again.');
        btn.disabled = false; btn.textContent = 'Hold';
        addMsg(msg, 'err');
      }).catch(function () {
        btn.disabled = false; btn.textContent = 'Hold';
        addMsg('Connection problem. Please try again.', 'err');
      });
  }

  function askHoldDetails(stock, btn) {
    var box = document.createElement('div');
    box.className = 'm bot';
    box.innerHTML = '<div>To send the hold request for stock #' + esc(stock) + ', please enter your details:</div>' +
      '<form class="hf" style="margin-top:8px;display:flex;flex-direction:column;gap:6px">' +
      '<input name="name" class="hi" placeholder="Your name *" maxlength="120">' +
      '<input name="company" class="hi" placeholder="Company" maxlength="120">' +
      '<input name="email" class="hi" type="email" placeholder="Email" maxlength="160">' +
      '<input name="phone" class="hi" type="tel" placeholder="Phone" maxlength="40">' +
      '<div class="note" style="text-align:left">Enter an email or a phone number.</div>' +
      '<button class="btn hold" type="submit">Send hold request</button></form>';
    log.appendChild(box); scroll();
    box.querySelector('form').onsubmit = function (e) {
      e.preventDefault();
      var f = e.target;
      var get = function (k) { return f.querySelector('[name="' + k + '"]').value.trim(); };
      var d = { name: get('name'), company: get('company'), email: get('email'), phone: get('phone') };
      if (!d.name || (!d.email && !d.phone)) { addMsg('Please enter your name and an email or phone number.', 'err'); return; }
      f.querySelector('button').disabled = true;
      submitHold(stock, d, btn, box);
    };
  }

  function askShare(stocks, holder, summary) {
    holder.innerHTML = '<form class="hf" style="display:flex;gap:6px;margin-top:6px;align-items:center">' +
      '<input name="email" class="hi" type="email" placeholder="Email address" maxlength="160" style="flex:1;min-width:0">' +
      '<button class="btn hold" type="submit">Send</button></form>';
    holder.querySelector('form').onsubmit = function (e) {
      e.preventDefault();
      var email = e.target.querySelector('[name="email"]').value.trim();
      if (!email) { addMsg('Please enter an email address.', 'err'); return; }
      var btn = e.target.querySelector('button');
      btn.disabled = true;
      var headers = { 'Content-Type': 'application/json' };
      if (TOKEN) headers['Authorization'] = 'Bearer ' + TOKEN;
      fetch(API + '/api/share', { method: 'POST', headers: headers, body: JSON.stringify({ email: email, stock_numbers: stocks, summary: summary || '' }) })
        .then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (j) { return { ok: r.ok, j: j }; });
        })
        .then(function (res) {
          if (res.ok) {
            holder.innerHTML = '';
            addMsg(res.j.message, 'bot');
            return;
          }
          btn.disabled = false;
          var d = res.j.detail;
          addMsg(typeof d === 'string' ? d : 'Could not send the email. Please try again.', 'err');
        }).catch(function () {
          btn.disabled = false;
          addMsg('Connection problem. Please try again.', 'err');
        });
    };
  }

  function addCards(cards, reply) {
    if (!cards || !cards.length) return;
    var wrap = document.createElement('div');
    wrap.className = 'cards';
    cards.forEach(function (c) {
      var el = document.createElement('div');
      el.className = 'card';
      var img = safeUrl(c.image_url);
      var badges = [];
      if (c.treatments) badges.push('<span class="b w">' + esc(c.treatments) + '</span>');
      if (c.lab) badges.push('<span class="b">' + esc(c.lab) + '</span>');
      if (c.pair_with_stock_number) badges.push('<span class="b">Pair ' + (c.pair_separable === false ? '(sold together)' : '') + '</span>');
      if (c.cut_grade) badges.push('<span class="b">Cut: ' + esc(c.cut_grade) + '</span>');
      var sub = [c.color, c.clarity].filter(Boolean).map(esc).join(' &middot; ');
      var price = c.total_price != null
        ? '<div class="pr">' + money(c.total_price) + ' <small>' + money(c.price_per_carat) + '/ct</small></div>' : '';
      var links = '';
      if (safeUrl(c.video_url)) links += '<a class="btn alt" target="_blank" rel="noopener noreferrer" href="' + esc(watchUrl(c.video_url)) + '">Video</a>';
      if (safeUrl(c.certificate_image_url)) links += '<a class="btn alt" target="_blank" rel="noopener noreferrer" href="' + esc(safeUrl(c.certificate_image_url)) + '">Certificate</a>';
      var vid = safeUrl(c.video_url);
      var player = /\/embed\//.test(vid)
        ? '<div class="vid"><iframe src="' + esc(vid) + '" title="Video of stock ' + esc(c.stock_number) + '" loading="lazy" allow="encrypted-media; picture-in-picture" allowfullscreen referrerpolicy="strict-origin-when-cross-origin"></iframe></div>'
        : '';
      el.innerHTML =
        (img ? '<a class="img" href="' + esc(img) + '" target="_blank" rel="noopener noreferrer" aria-label="Open full photo of stock ' + esc(c.stock_number) + '"></a>' : '<div class="img">No image</div>') +
        player +
        '<div class="cb"><div class="t">' + esc(c.carat) + ' ct ' + esc(c.shape) + '</div>' +
        (sub ? '<div class="s">' + sub + '</div>' : '') +
        (c.measurements_mm ? '<div class="n">' + esc(c.measurements_mm) + ' mm</div>' : '') +
        '<div class="bd">' + badges.join('') + '</div>' + price +
        '<div class="n">Stock #' + esc(c.stock_number) + '</div>' +
        '<div class="act"><button class="btn" data-stock="' + esc(c.stock_number) + '">Ask about this</button><button class="btn hold" data-hold="' + esc(c.stock_number) + '">Hold</button>' + links + '</div></div>';
      if (img) { // set via style property so the URL can never break out of an attribute
        var im = el.querySelector('.img');
        im.style.backgroundImage = 'url("' + img.replace(/["\\\n\r]/g, '') + '")';
      }
      wrap.appendChild(el);
    });
    wrap.addEventListener('click', function (e) {
      var h = e.target.closest('button[data-hold]');
      if (h) { holdStock(h.getAttribute('data-hold'), h); return; }
      var b = e.target.closest('button[data-stock]');
      if (b) ask('Tell me more about stock #' + b.getAttribute('data-stock') + ', and how I can request a hold or quote.');
    });
    var strip = document.createElement('div');
    strip.className = 'strip';
    strip.innerHTML = '<button class="arr l" aria-label="Scroll cards left">&#8249;</button><button class="arr r" aria-label="Scroll cards right">&#8250;</button>';
    strip.insertBefore(wrap, strip.firstChild);
    strip.querySelector('.l').onclick = function () { wrap.scrollBy({ left: -240, behavior: 'smooth' }); };
    strip.querySelector('.r').onclick = function () { wrap.scrollBy({ left: 240, behavior: 'smooth' }); };
    log.appendChild(strip);
    var share = document.createElement('div');
    share.style.alignSelf = 'flex-start';
    share.innerHTML = '<button class="btn alt" type="button">Email these results</button>';
    share.querySelector('button').onclick = function () {
      askShare(cards.map(function (c) { return c.stock_number; }), share, reply);
    };
    log.appendChild(share);
    scroll();
  }

  function greet() {
    addMsg('Hi! I can search our inventory of loose diamonds: colorless and fancy colors, pairs, and 100+ shapes. What are you looking for?', 'bot');
    var c = document.createElement('div'); c.className = 'chips';
    SUGGESTIONS.forEach(function (s) {
      var b = document.createElement('button'); b.className = 'chip'; b.type = 'button'; b.textContent = s;
      b.onclick = function () { c.remove(); ask(s); };
      c.appendChild(b);
    });
    log.appendChild(c);
  }

  function setBusy(v) { busy = v; send.disabled = v; ta.disabled = v; if (!v) ta.focus(); }

  function ask(text) {
    text = (text || '').trim();
    if (!text || busy) return;
    var chips = log.querySelector('.chips'); if (chips) chips.remove();
    addMsg(text, 'me');
    history.push({ role: 'user', content: text });
    setBusy(true);
    var typing = addMsg('', 'bot'); typing.innerHTML = '<span class="dots"><i></i><i></i><i></i></span>';
    var headers = { 'Content-Type': 'application/json' };
    if (TOKEN) headers['Authorization'] = 'Bearer ' + TOKEN;
    fetch(API + '/api/chat', {
      method: 'POST', headers: headers,
      body: JSON.stringify({ messages: history.slice(-20) })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.detail || 'Something went wrong. Please try again.');
        return j;
      });
    }).then(function (j) {
      typing.remove();
      addMsg(j.reply, 'bot');
      history.push({ role: 'assistant', content: j.reply });
      addCards(j.cards, j.reply);
    }).catch(function (e) {
      typing.remove();
      history.pop();
      addMsg(e && e.message ? e.message : 'Connection problem. Please try again.', 'err');
    }).then(function () { setBusy(false); });
  }

  function open() {
    panel.classList.add('open'); fab.style.display = 'none';
    if (!log.children.length) greet();
    ta.focus();
  }
  function close() { panel.classList.remove('open'); fab.style.display = ''; fab.focus(); }

  fab.onclick = open;
  $('.x:not(.exp)').onclick = close;
  $('.exp').onclick = function () {
    var big = panel.classList.toggle('big');
    this.setAttribute('aria-label', big ? 'Shrink chat' : 'Expand chat');
    this.title = big ? 'Shrink' : 'Expand';
  };
  panel.addEventListener('keydown', function (e) { if (e.key === 'Escape') close(); });
  form.addEventListener('submit', function (e) { e.preventDefault(); var t = ta.value; ta.value = ''; ta.style.height = ''; ask(t); });
  ta.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
  });
  ta.addEventListener('input', function () { ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight, 96) + 'px'; });
})();

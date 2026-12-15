/* =========================================================
   博物学家 · 前端逻辑
   ========================================================= */
'use strict';

const $  = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

const state = {
  view: 'home',
  taxa: [],
  selected: null,
  quiz: null,
  answered: false,
  expedition: null,
  user: { name: '采集者', xp: 0, level: 1, streak: 0, mastered: 0, accuracy: null,
          collection: 0, expeditions: {} },
  stats: {},
  imagesByTaxon: {},
};

/* ---------- API ---------- */
async function api(path, opts) {
  const res = await fetch(path, opts);
  if (!res.ok) throw new Error(`${res.status} ${path}`);
  return res.json();
}
async function apiPost(path, body) {
  return api(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

/* ---------- 工具 ---------- */
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

function assetUrl(p) {
  if (!p) return '';
  const s = String(p).replace(/\\/g, '/');
  // 图鉴库里的图片有三种存放方式：
  //   assets/figures/...(旧)  figures/...(入库切图)  plates/...(整版图)
  // 后端分别挂在 /assets/、/figures/、/plates/ 下，这里按前缀路由。
  if (s.startsWith('figures/')) return '/' + s;
  if (s.startsWith('plates/')) return '/' + s;
  return '/assets/' + s.replace(/^assets\//, '');
}

async function loadStats() {
  try {
    state.stats = await api('/api/stats');
    renderStats();
  } catch (e) { console.warn('stats', e); }
}

function renderStats() {
  const s = state.stats;
  const items = [
    ['物种', s.species], ['属', s.genera], ['科', s.families],
    ['识别特征', s.characters], ['图片', s.images], ['图版', s.plates],
    ['题目', s.questions], ['图鉴', s.books],
  ];
  $('#statsRow').innerHTML = items.map(([l, n]) =>
    `<div class="stat"><div class="num">${n ?? 0}</div><div class="lbl">${l}</div></div>`
  ).join('');
}

/* ---------- 图鉴库 ---------- */
async function loadTaxa() {
  const q = $('#searchInput').value.trim();
  const rank = $('#rankFilter').value || 'species';
  const params = new URLSearchParams();
  if (q) params.set('q', q);
  params.set('rank', rank);
  if ($('#bookFilter') && $('#bookFilter').value) {
    params.set('book', $('#bookFilter').value);
  }
  params.set('limit', '120');

  try {
    const data = await api('/api/taxa?' + params);
    state.taxa = data.items || [];
    renderTaxa();
  } catch (e) {
    $('#taxonGrid').innerHTML =
      `<div class="empty-state"><div class="empty-icon">⚠️</div><p>无法连接本地服务<br>请先运行 <code>python tools/serve.py</code></p></div>`;
  }
}

/* ---------- 图鉴库刷新 ----------
   入库完成后 / 用户手动点击时调用：重新拉取物种、统计、筛选下拉，
   保证新入库的图鉴立刻可见（后端每请求都实时查库，无需清缓存）。 */
async function refreshLibrary() {
  const btn = $('#btnRefreshLib');
  if (btn) { btn.disabled = true; btn.textContent = '⟳ 刷新中…'; }
  // 保留用户当前的筛选条件（下拉重建后不会再重置回去）
  const keep = {
    q: $('#searchInput') ? $('#searchInput').value : '',
    rank: $('#rankFilter') ? $('#rankFilter').value : 'species',
    book: $('#bookFilter') ? $('#bookFilter').value : '',
  };
  state.selected = null;
  const dp = $('#detailPanel');
  if (dp) {
    dp.innerHTML = '<div class="empty-state"><div class="empty-icon">📖</div>' +
      '<p>选择一个物种查看<br>识别特征、图片与相似种</p></div>';
  }
  try {
    await Promise.all([loadTaxa(), loadStats(), loadTrainFilters()]);
    // 恢复筛选（新下拉选项里若仍有原书则继续按它筛选）
    if ($('#rankFilter')) $('#rankFilter').value = keep.rank;
    if ($('#bookFilter') && keep.book &&
        [...$('#bookFilter').options].some(o => o.value === keep.book)) {
      $('#bookFilter').value = keep.book;
    }
    if ($('#searchInput')) $('#searchInput').value = keep.q;
    if (keep.q || keep.rank !== 'species' || keep.book) await loadTaxa();
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '⟳ 刷新'; }
  }
}

function renderTaxa() {
  const grid = $('#taxonGrid');
  if (!state.taxa.length) {
    grid.innerHTML =
      `<div class="empty-state"><div class="empty-icon">🔍</div><p>没有匹配的物种<br><small>数据库为空时请先运行建库脚本</small></p></div>`;
    return;
  }
  grid.innerHTML = state.taxa.map(t => `
    <div class="card ${state.selected === t.id ? 'selected' : ''}" data-id="${t.id}">
      <div class="thumb" ${t.image ? `style="background-image:url('${assetUrl(t.image)}')"` : ''}>${t.image ? '' : '🪲'}</div>
      <div class="cap">
        <div class="zh">${esc(t.name_zh)}</div>
        <div class="la">${esc(t.name_latin || '')}</div>
      </div>
    </div>`).join('');
}

async function selectTaxon(id) {
  state.selected = id;
  $$('#taxonGrid .card').forEach(c =>
    c.classList.toggle('selected', Number(c.dataset.id) === id));

  const panel = $('#detailPanel');
  panel.innerHTML = '<div class="empty-state"><div class="empty-icon">⏳</div><p>加载中…</p></div>';

  try {
    const d = await api('/api/taxon/' + id);
    panel.innerHTML = renderDetail(d);
    panel.querySelectorAll('.sib-list li').forEach(li => {
      li.onclick = () => selectTaxon(Number(li.dataset.id));
    });
    bindImageZoom(panel);
  } catch (e) {
    panel.innerHTML = `<div class="empty-state"><div class="empty-icon">⚠️</div><p>加载失败</p></div>`;
  }
}

function renderDetail(d) {
  const chars = (d.characters || []).map(c => `
    <li class="w${c.weight || 1}">
      ${c.body_part ? `<span class="part">${esc(c.body_part)}</span>` : ''}
      ${esc(c.char_text)}
    </li>`).join('');

  const figs = (d.images || []).map(im => `
    <img src="${assetUrl(im.file_path)}" alt="${esc(im.caption || d.name_zh)}"
         title="${esc(im.caption || '')}" loading="lazy">`).join('');

  const sibs = (d.siblings || []).map(s => `
    <li data-id="${s.id}">
      <span>${esc(s.name_zh)}</span>
      <span class="la">${esc(s.name_latin || '')}</span>
    </li>`).join('');

  const conf = (d.confusables || []).map(c => `
    <li data-id="${c.taxon_id}">
      <span>${esc(c.name_zh)}</span>
      <span class="la">${esc(c.name_latin || '')}</span>
    </li>`).join('');

  return `
    <h2 class="detail-title">${esc(d.name_zh)}</h2>
    <p class="detail-latin">${esc(d.name_latin || '')}</p>
    ${d.authority ? `<p class="detail-auth">${esc(d.authority)}</p>` : ''}

    <div class="tag-row">
      <span class="tag green">${d.rank === 'species' ? '种' : d.rank === 'genus' ? '属' : esc(d.rank)}</span>
      ${d.rarity ? `<span class="tag">${esc(d.rarity)}</span>` : ''}
      ${d.habitat ? `<span class="tag">${esc(d.habitat)}</span>` : ''}
    </div>

    ${d.distribution_cn ? `
      <div class="detail-section">
        <h4>分布</h4>
        <div style="font-size:12.5px;color:var(--ink-2);line-height:1.7">${esc(d.distribution_cn)}</div>
      </div>` : ''}

    ${figs ? `
      <div class="detail-section">
        <h4>图版</h4>
        <div class="fig-gallery">${figs}</div>
      </div>` : ''}

    ${chars ? `
      <div class="detail-section">
        <h4>识别特征</h4>
        <ul class="char-list">${chars}</ul>
      </div>` : `
      <div class="detail-section">
        <h4>识别特征</h4>
        <div style="font-size:12.5px;color:var(--ink-3)">尚未录入识别特征</div>
      </div>`}

    ${sibs ? `
      <div class="detail-section">
        <h4>同属其他种</h4>
        <ul class="sib-list">${sibs}</ul>
      </div>` : ''}

    ${conf ? `
      <div class="detail-section">
        <h4>易混种</h4>
        <ul class="sib-list">${conf}</ul>
      </div>` : ''}
  `;
}

/* ---------- 野外考察（剧情关卡） ---------- */
// 每个考察点 = 一个关卡：按图鉴或分类目出题，限时连答，按正确率结算星数。
// 通关后解锁下一个点，形成"考察路线"。
const EXPEDITION_SITES = [
  { id: 'suburb_garden', name: '去郊野', icon: '🌼', desc: '从最常见的访花昆虫开始。',
    book: '', order: '', qtype: 'image_ident', n: 5, need: 3 },
  { id: 'beijing_forest', name: '去山林', icon: '🌲', desc: '林间昆虫，干扰项更近。',
    book: '2', order: '', qtype: 'all', n: 6, need: 4 },
  { id: 'warmup_farm', name: '去田园', icon: '🌾', desc: '农业害虫集中出现。',
    book: '1', order: '', qtype: 'all', n: 6, need: 4 },
  { id: 'coleoptera_night', name: '鞘翅目专训', icon: '🪲', desc: '灯下鞘翅目专场。',
    book: '', order: '427', qtype: 'all', n: 8, need: 6 },
  { id: 'lepidoptera_meadow', name: '鳞翅目转训', icon: '🦋', desc: '蝴蝶与蛾类。',
    book: '', order: '979', qtype: 'all', n: 8, need: 6 },
  { id: 'hemiptera_wetland', name: '半翅目转训', icon: '🐞', desc: '蝽、蝉、飞虱。',
    book: '', order: '78', qtype: 'all', n: 8, need: 6 },
  { id: 'wang_jiayuan', name: '王家园昆虫', icon: '📕', desc: '整本图鉴大考察。',
    book: '1', order: '', qtype: 'all', n: 10, need: 8 },
];

function siteUnlocked(i) {
  if (i === 0) return true;
  const prev = EXPEDITION_SITES[i - 1].id;
  return (state.user.expeditions || {})[prev] > 0;
}

function siteStars(site) {
  return (state.user.expeditions || {})[site.id] || 0;
}

function renderExpeditionMap() {
  const el = $('#expMap');
  if (!el) return;
  const collected = state.user.collection || 0;
  el.innerHTML = `
    <div class="exp-summary">🧭 已采集标本卡 <b>${collected}</b> 张 ·
      已通关考察点 <b>${Object.keys(state.user.expeditions || {}).length}</b> / ${EXPEDITION_SITES.length}</div>
    <div class="exp-route">
      ${EXPEDITION_SITES.map((s, i) => {
        const open = siteUnlocked(i);
        const stars = siteStars(s);
        return `
        <button class="exp-site ${open ? '' : 'locked'} ${stars ? 'cleared' : ''}"
                data-site="${s.id}" ${open ? '' : 'disabled'}>
          <span class="exp-icon">${open ? s.icon : '🔒'}</span>
          <span class="exp-name">${s.name}</span>
          <span class="exp-desc">${stars ? '★'.repeat(stars) + '☆'.repeat(3 - stars) : s.desc}</span>
        </button>`;
      }).join('<span class="exp-path">⋯</span>')}
    </div>`;
  $$('.exp-site', el).forEach(b => {
    b.onclick = () => startExpedition(b.dataset.site);
  });
}

function startExpedition(siteId) {
  const site = EXPEDITION_SITES.find(s => s.id === siteId);
  if (!site) return;
  state.expedition = { site, idx: 0, right: 0, total: site.n, running: true };
  // 考察模式的出题参数
  if ($('#trainBook')) $('#trainBook').value = site.book || '';
  if ($('#trainOrder')) $('#trainOrder').value = site.order || '';
  if ($('#trainQType')) $('#trainQType').value = site.qtype || 'all';
  if ($('#trainDiff')) $('#trainDiff').value = '2';
  switchView('train');
  renderExpeditionHud();
  loadQuiz();
}

function renderExpeditionHud() {
  const hud = $('#expHud');
  if (!hud) return;
  const ex = state.expedition;
  if (!ex || !ex.running) { hud.hidden = true; hud.innerHTML = ''; return; }
  hud.hidden = false;
  hud.innerHTML = `<span class="exp-hud-title">${ex.site.icon} ${ex.site.name}</span>
    <span>第 <b>${Math.min(ex.idx + 1, ex.total)}</b> / ${ex.total} 题</span>
    <span>答对 <b>${ex.right}</b></span>
    <button class="btn ghost" id="expQuit">退出考察</button>`;
  const quit = $('#expQuit');
  if (quit) quit.onclick = () => {
    state.expedition = null;
    renderExpeditionHud();
    renderExpeditionMap();
  };
}

async function finishExpedition() {
  const ex = state.expedition;
  if (!ex) return;
  const stars = ex.right >= ex.site.need
    ? (ex.right >= ex.total ? 3 : (ex.right >= Math.ceil(ex.total * 0.8) ? 2 : 1))
    : 0;
  let summary = ex.right >= ex.site.need
    ? `考察完成！答对 ${ex.right}/${ex.total}，获得 ${'★'.repeat(stars)}`
    : `未达标：答对 ${ex.right}/${ex.total}，需要 ${ex.site.need} 题。`;
  try {
    const r = await apiPost('/api/expedition/clear', {
      name: state.user.name, site: ex.site.id, stars });
    if (r.user) Object.assign(state.user, r.user);
    if (r.expeditions) state.user.expeditions = r.expeditions;
  } catch (e) { /* 离线也不阻塞 */ }
  state.expedition = null;
  renderExpeditionHud();
  $('#qStem').textContent = '考察结束';
  $('#qFigure').innerHTML = '';
  $('#qOptions').innerHTML = '';
  const fb = $('#qFeedback');
  fb.className = 'q-feedback show ' + (stars ? 'good' : 'bad');
  fb.innerHTML = `${esc(summary)}<br><small>点「下一题」重新挑战，或回「成长」查看考察地图。</small>`;
  renderExpeditionMap();
}

function maybeAdvanceExpedition() {
  const ex = state.expedition;
  if (!ex || !ex.running) return false;
  ex.idx += 1;
  if (ex.idx >= ex.total) {
    finishExpedition();
    return true;
  }
  renderExpeditionHud();
  return false;
}

/* ---------- 训练场 ---------- */
async function loadQuiz() {
  const scope = $('#trainScope').value;
  const diff = $('#trainDiff').value;
  const qtype = $('#trainQType').value;
  const distractor = ($('#trainDistractor') || {}).value || 'auto';

  $('#qStem').textContent = '正在准备题目…';
  $('#qOptions').innerHTML = '';
  $('#qFigure').innerHTML = '';
  $('#qFeedback').className = 'q-feedback';
  const nb = $('#btnNext');
  if (nb) nb.hidden = true;
  // 非考察模式进入时，清除残留的考察 HUD
  if (!(state.expedition && state.expedition.running)) renderExpeditionHud();

  try {
    // 题库优先（题目已校对过，含四种题型）；题库为空时回退到实时生成
    let q = null;
    try {
      q = await api(`/api/quiz/bank?qtype=${qtype}&difficulty=${diff}` +
                    `&book_id=${$('#trainBook')?.value || ''}` +
                    `&order_id=${$('#trainOrder')?.value || ''}`);
    } catch (e) {
      q = null;
    }
    if (!q || !q.options || !q.options.length) {
      if (($('#trainBook')?.value) || ($('#trainOrder')?.value)) {
        // 用户明确选了图鉴/分类目，不要静默换成别的来源
        throw new Error('所选图鉴或分类目下暂无匹配题目，请换个筛选。');
      }
      q = await api(`/api/quiz?scope=${scope}&difficulty=${diff}` +
                    `&distractor=${distractor}`);
    }
    state.quiz = q;
    state.answered = false;
    renderQuiz(q);
  } catch (e) {
    $('#qStem').textContent = '无法生成题目';
    $('#qFeedback').className = 'q-feedback show bad';
    $('#qFeedback').innerHTML = e.message && e.message.includes('筛选')
      ? esc(e.message)
      : '数据库中暂无物种数据。请先运行建库脚本 <code>python tools/process_book.py ...</code>';
  }
}

function renderQuiz(q) {
  $('#qStem').textContent = q.stem;

  // 标本图：看图辨认是训练的核心形式
  if (q.image) {
    $('#qFigure').innerHTML =
      `<img src="${assetUrl(q.image)}" alt="标本图" loading="eager">
       ${q.image_caption ? `<div class="fig-cap">${esc(q.image_caption)}</div>` : ''}`;
    bindImageZoom($('#qFigure'));
  } else {
    $('#qFigure').innerHTML = '';
  }

  // 题型徽标
  const TYPE_LABEL = {
    image_ident: '看图识种',
    character: '特征归属',
    reverse: '反向辨识',
    pair: '同属辨析',
  };
  const badge = TYPE_LABEL[q.qtype] || '随机挑战';
  const modeEl = $('#trainMode');
  if (modeEl) modeEl.textContent = badge;

  // 干扰项来源标注：同属干扰项对专业辨识最重要
  $('#qOptions').innerHTML = q.options.map(o => {
    const src = o.source || '';
    // 干扰项来源标签：从近到远 —— 同属 / 同科 / 同目 / 随机
    let tag = '';
    if (src === 'same_genus') tag = '<span class="opt-tag">同属</span>';
    else if (src === 'same_family') tag = '<span class="opt-tag alt">同科</span>';
    else if (src === 'same_order') tag = '<span class="opt-tag alt">同目</span>';
    else if (src === 'other_species' || src === 'only_b')
      tag = '<span class="opt-tag alt">他种</span>';
    return `
    <div class="opt" data-id="${o.taxon_id != null ? o.taxon_id : o.id}"
         data-correct="${o.correct}">
      <span class="key">${o.id}</span>
      <span class="txt">${esc(o.text)}</span>
      ${tag}
    </div>`;
  }).join('');

  $$('#qOptions .opt').forEach(el => {
    el.onclick = () => answer(el);
  });
}

async function answer(el) {
  if (state.answered || !state.quiz) return;
  state.answered = true;

  // 题目可以是"看图识种"（按 taxon_id 判定），
  // 也可以是"特征归属/反向辨识/同属辨析"（按选项 id 判定）。
  const optId = el.querySelector('.key').textContent.trim();
  const correctOpt = state.quiz.options.find(o => o.correct);
  const isRight = el.dataset.correct === 'true';

  $$('#qOptions .opt').forEach(o => {
    o.classList.add('locked');
    if (o.dataset.correct === 'true') o.classList.add('correct');
  });
  if (!isRight) el.classList.add('wrong');

  const fb = $('#qFeedback');
  fb.className = 'q-feedback show ' + (isRight ? 'good' : 'bad');

  let extra = '';
  if (!isRight) {
    extra = `<br><small>你选择了「${esc(el.querySelector('.txt').textContent.trim())}」</small>`;
  }

  const explain = state.quiz.explanation
    ? `<br><small>${esc(state.quiz.explanation)}</small>` : '';

  fb.innerHTML = `
    <b>${isRight ? '✓ 正确' : '✗ 不正确'}</b> — 正确答案：
    <b>${esc(correctOpt.text)}</b>${extra}${explain}
    <br><small>提示：点「同属其他种」查看易混种的区分要点</small>`;

  // 答错时附上正确答案的物种详情：学名、分布与形态特征，帮助复盘
  if (!isRight) {
    const correctTaxonId = (state.quiz.taxon && state.quiz.taxon.id)
      || correctOpt.taxon_id;
    if (correctTaxonId) {
      const slot = document.createElement('div');
      slot.className = 'fb-detail';
      slot.innerHTML = '<small>正在载入正确答案详情…</small>';
      fb.appendChild(slot);
      try {
        const d = await api('/api/taxon/' + correctTaxonId);
        const meta = [];
        if (d.authority) meta.push(esc(d.authority));
        if (d.distribution_cn) meta.push('分布：' + esc(d.distribution_cn));
        if (d.habitat) meta.push('生境：' + esc(d.habitat));
        if (d.body_length) meta.push('体长：' + esc(d.body_length));
        const chars = (d.characters || []).slice(0, 6)
          .map(ch => `<li><span class="part">${esc(ch.body_part || '整体')}</span>${esc(ch.char_text)}</li>`)
          .join('');
        slot.innerHTML = `
          <div class="fb-title">正确答案详情</div>
          <div class="fb-name">${esc(d.name_zh || '')} <span class="la">${esc(d.name_latin || '')}</span></div>
          ${meta.length ? `<div class="fb-meta">${meta.join(' · ')}</div>` : ''}
          ${chars ? `<div class="fb-sub">识别特征</div><ul class="fb-chars">${chars}</ul>`
                  : '<div class="fb-meta">该种暂无录入的形态特征，可在图鉴库中查看图片与原文描述。</div>'}
          ${d.raw_description ? `<div class="fb-sub">原文描述（节选）</div><div class="fb-raw">${esc(String(d.raw_description).slice(0, 300))}${String(d.raw_description).length > 300 ? '…' : ''}</div>` : ''}`;
      } catch (e) {
        slot.innerHTML = '<small>正确答案详情载入失败，请在图鉴库中搜索该物种查看。</small>';
      }
    }
  }

  // 提交并更新游戏化数据
  try {
    const r = await apiPost('/api/answer', {
      name: state.user.name,
      chosen: correctOpt.taxon_id != null ? correctOpt.taxon_id : null,
      chosen_opt: optId,
      correct: isRight,
      qtype: state.quiz.qtype || 'image_ident',
      taxon_id: state.quiz.taxon ? state.quiz.taxon.id : null,
    });
    // 服务端返回完整用户状态，直接合并
    if (r.user) Object.assign(state.user, r.user);
    else {
      state.user.xp = r.xp;
      state.user.level = r.level;
      state.user.streak = r.user ? r.user.streak : state.user.streak;
    }
    // 新采集的标本卡：弹提示并刷新收集册
    if (r.new_card) {
      const nm = state.quiz.taxon ? state.quiz.taxon.name_zh
                                 : correctOpt.text;
      showCardToast(nm);
    }
    // 精灵伙伴成长反馈：进化全屏动画 / 升级轻提示 / 经验漂字
    if (r.companion) {
      state.user.companion = r.companion;
      if (r.companion_evolved) {
        setTimeout(() => showEvolution(r.companion, r.companion_from_stage, r.companion_to_stage), 350);
      } else if (r.companion_leveled) {
        showCompanionToast(`伙伴升级到 Lv.${r.companion.level}！`, true);
        if (state.view === 'growth') renderCompanion();
      } else if (r.companion_gain) {
        const fbEl = $('#qFeedback');
        if (fbEl) {
          const s = document.createElement('div');
          s.className = 'comp-gain';
          s.textContent = `伙伴经验 +${r.companion_gain}`;
          fbEl.appendChild(s);
        }
      }
    }
    $('#trainStreak').textContent = `🔥 ${state.user.streak}`;
    updateUserChip();
    // 考察模式：记录对错，给「下一题」按钮
    const ex = state.expedition;
    if (ex && ex.running) {
      if (isRight) ex.right += 1;
      const nextBtn = $('#btnNext');
      if (nextBtn) {
        nextBtn.hidden = false;
        nextBtn.textContent = ex.idx + 1 >= ex.total ? '结算考察' : '下一题';
        nextBtn.onclick = () => {
          nextBtn.hidden = true;
          if (!maybeAdvanceExpedition()) loadQuiz();
        };
      }
    }
  } catch (e) { /* 离线时不阻塞 */ }
}

function showCardToast(name) {
  let el = $('#cardToast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'cardToast';
    el.className = 'card-toast';
    document.body.appendChild(el);
  }
  el.innerHTML = `<span class="ct-icon">🃏</span>
    <span>新标本卡：<b>${esc(name)}</b></span>`;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 2600);
}

function updateUserChip() {
  const u = state.user;
  $('#lvlBadge').textContent = `Lv.${u.level}`;
  if (u.title) $('#lvlBadge').title = u.title;
  $('#xpText').textContent = `${u.xp} XP`;
  // 下一个称号所需 XP（与后端 LEVEL_TITLES 一致）
  const thresholds = [0, 100, 300, 700];
  const next = thresholds.find(t => t > u.xp) || thresholds[thresholds.length - 1];
  const prev = [...thresholds].reverse().find(t => t <= u.xp) || 0;
  const pct = next === prev ? 100 : Math.min(100, ((u.xp - prev) / (next - prev)) * 100);
  $('#xpFill').style.width = pct + '%';
}

/* ---------- 标本卡收集册 ---------- */
async function loadCollection() {
  const el = $('#collectionBoard');
  if (!el) return;
  let data;
  try {
    data = await api(`/api/collection?name=${encodeURIComponent(state.user.name)}`);
  } catch (e) {
    el.innerHTML = '<div class="hint err">收集册读取失败</div>';
    return;
  }
  const groups = (data.groups || []).filter(g => g.total > 0);
  const head = `<div class="coll-head">📒 已采集 <b>${data.collected}</b> / ${data.total} 种</div>`;
  el.innerHTML = head + groups.map(g => `
    <div class="coll-group">
      <div class="coll-group-title">${esc(g.name_zh)}
        <span>${g.collected}/${g.total}</span></div>
      <div class="coll-cards">
        ${g.cards.map(cd => `
          <div class="spec-card ${cd.collected ? 'got' : 'missing'}"
               title="${esc(cd.name_zh)} ${esc(cd.name_latin || '')}">
            ${cd.collected && cd.image
              ? `<img src="${assetUrl(cd.image)}" alt="" loading="lazy">`
              : `<div class="sc-silhouette">${cd.collected ? '🃏' : '?'}</div>`}
            <div class="sc-name">${cd.collected ? esc(cd.name_zh) : '未采集'}</div>
            ${cd.collected ? `<button class="btn ghost sm sc-partner" data-partner="${cd.id}">结为伙伴</button>` : ''}
          </div>`).join('')}
      </div>
    </div>`).join('');
  $$('.sc-partner', el).forEach(b => {
    b.onclick = (ev) => { ev.stopPropagation(); setCompanion(Number(b.dataset.partner), b); };
  });
}

/* ---------- 精灵伙伴 ---------- */
const COMP_STAGE_ORDER = ['幼体', '成长', '蜕变', '成熟', '完全体'];
const COMP_INTERACT_META = {
  feed: { label: '🍃 喂食', desc: '+8 经验 · 冷却1小时' },
  pat: { label: '✋ 摸头', desc: '亲密度+5 · 冷却1分钟' },
  train: { label: '⚔️ 特训', desc: '+15 经验 · 冷却30分钟' },
};
function fmtCd(sec) {
  if (!sec || sec <= 0) return '';
  if (sec < 60) return sec + '秒';
  if (sec < 3600) return Math.ceil(sec / 60) + '分钟';
  return (sec / 3600).toFixed(1).replace(/\.0$/, '') + '小时';
}
function stagePips(stage) {
  const idx = Math.max(0, COMP_STAGE_ORDER.indexOf(stage));
  return COMP_STAGE_ORDER.map((s, i) =>
    `<span class="stage-pip ${i <= idx ? 'on' : ''}" title="${s}">${i <= idx ? '●' : '○'}</span>`).join('')
    + `<span class="stage-nm">${esc(stage)}</span>`;
}
function renderCompanion() {
  const el = $('#companionPanel');
  if (!el) return;
  const c = state.user.companion;
  if (!c) {
    el.innerHTML = `<div class="companion-card empty">
      <div class="comp-egg">🥚</div>
      <div class="comp-empty-txt">
        <div class="comp-empty-title">还没有伙伴精灵</div>
        <p>在下方收集册中，把任意已采集物种点「结为伙伴」，它会陪你训练、升级并进化（幼体 → 成长 → 蜕变 → 成熟 → 完全体）。答对题目可获得伙伴经验，首次采集与伙伴同种还有额外经验。</p>
      </div>
    </div>`;
    return;
  }
  const st = c.stats || {};
  const statRow = (k, label, max) => `
    <div class="comp-stat"><span class="cs-label">${label}</span>
      <span class="cs-bar"><i style="width:${Math.min(100, st[k] / max * 100)}%"></i></span>
      <span class="cs-val">${st[k] ?? '-'}</span></div>`;
  const cds = c.cooldowns || {};
  const btn = (act) => {
    const cd = cds[act] || 0;
    const m = COMP_INTERACT_META[act];
    return `<button class="btn ghost comp-act" data-act="${act}" ${cd > 0 ? 'disabled' : ''}>
      ${cd > 0 ? '⏳ ' + fmtCd(cd) : m.label}
      <small>${m.desc}</small></button>`;
  };
  el.innerHTML = `<div class="companion-card">
    <div class="comp-stage-badge">${stagePips(c.stage)}</div>
    <div class="comp-main">
      <div class="comp-fig" id="compFig">
        ${c.image ? `<img src="${assetUrl(c.image)}" alt="${esc(c.name_zh || '')}">`
                  : `<div class="comp-noimg">🐛</div>`}
        <span class="comp-lv">Lv.${c.level}</span>
      </div>
      <div class="comp-info">
        <div class="comp-name">${esc(c.name_zh || '')}
          <span class="la">${esc(c.name_latin || '')}</span></div>
        <div class="comp-meta">${esc(c.order_zh || '')} · 累计经验 ${c.exp}${c.exp_next ? ` / ${c.exp_next}` : ' · 已满级'}</div>
        <div class="comp-xp"><i style="width:${c.exp_progress ?? 0}%"></i></div>
        <div class="comp-stats">
          ${statRow('hp', '生命', 170)}${statRow('atk', '攻击', 90)}
          ${statRow('def', '防御', 80)}${statRow('spd', '速度', 90)}
        </div>
        <div class="comp-bond">💗 亲密度 ${st.bond ?? '-'}</div>
        <div class="comp-actions">${btn('feed')}${btn('pat')}${btn('train')}</div>
        <div class="comp-msg" id="compMsg"></div>
      </div>
    </div>
  </div>`;
  $$('.comp-act', el).forEach(b => {
    b.onclick = () => companionInteract(b.dataset.act, b);
  });
  // 点击伙伴图片也可摸头
  const fig = $('#compFig');
  if (fig) fig.onclick = () => companionInteract('pat', null);
}
async function companionInteract(act, btnEl) {
  const msgEl = $('#compMsg');
  try {
    const r = await apiPost('/api/companion/interact', {
      name: state.user.name, action: act,
    });
    if (r.companion) state.user.companion = r.companion;
    if (r.user) Object.assign(state.user, r.user);
    updateUserChip();
    renderCompanion();
    const m2 = $('#compMsg');
    if (m2) m2.textContent = r.message || '互动完成！';
    // 互动小动画：跳跃 + 爱心/星星粒子
    const fig = $('#compFig');
    if (fig) {
      fig.classList.remove('bounce'); void fig.offsetWidth; fig.classList.add('bounce');
      spawnParticles(fig, act === 'pat' ? '💗' : act === 'feed' ? '🍃' : '✨', 8);
    }
    if (r.evolved) {
      setTimeout(() => showEvolution(r.companion, r.from_stage, r.to_stage), 500);
    } else if (r.leveled) {
      showCompanionToast(`伙伴升级到 Lv.${r.companion.level}！`, true);
    }
  } catch (e) {
    let txt = e.message || '互动失败';
    try { const j = JSON.parse(String(e.message).slice(String(e.message).indexOf('{'))); } catch (_) {}
    if (msgEl) msgEl.textContent = '冷却中或互动失败，请稍后再试';
    // 冷却时刷新按钮倒计时
    try {
      const u = await api('/api/companion?name=' + encodeURIComponent(state.user.name));
      if (u.companion) { state.user.companion = u.companion; renderCompanion(); }
    } catch (_) {}
  }
}
async function setCompanion(tid, btnEl) {
  try {
    const r = await apiPost('/api/companion/set', {
      name: state.user.name, taxon_id: tid,
    });
    if (r.companion) state.user.companion = r.companion;
    if (r.user) Object.assign(state.user, r.user);
    updateUserChip();
    renderCompanion();
    showCompanionToast('已结为伙伴！去训练场答题让它升级吧', true);
    const panel = $('#companionPanel');
    if (panel) panel.scrollIntoView({ behavior: 'smooth', block: 'center' });
  } catch (e) {
    alert('结为伙伴失败：' + e.message);
  }
}
function showCompanionToast(text, good) {
  let el = $('#compToast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'compToast';
    el.className = 'card-toast comp-toast';
    document.body.appendChild(el);
  }
  el.innerHTML = `<span class="ct-icon">${good ? '⭐' : '💬'}</span><span>${esc(text)}</span>`;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 2800);
}
function spawnParticles(anchorEl, glyph, n) {
  if (!anchorEl) return;
  const rect = anchorEl.getBoundingClientRect();
  const layer = document.createElement('div');
  layer.className = 'particle-layer';
  layer.style.left = (rect.left + rect.width / 2) + 'px';
  layer.style.top = (rect.top + 20) + 'px';
  for (let i = 0; i < n; i++) {
    const s = document.createElement('span');
    s.className = 'particle';
    s.textContent = glyph;
    s.style.setProperty('--dx', (Math.random() * 140 - 70) + 'px');
    s.style.setProperty('--dy', (-(40 + Math.random() * 70)) + 'px');
    s.style.animationDelay = (Math.random() * 0.25) + 's';
    layer.appendChild(s);
  }
  document.body.appendChild(layer);
  setTimeout(() => layer.remove(), 1600);
}
function showEvolution(comp, fromStage, toStage) {
  if (!comp) return;
  let ov = $('#evoOverlay');
  if (ov) ov.remove();
  ov = document.createElement('div');
  ov.id = 'evoOverlay';
  ov.className = 'evo-overlay';
  ov.innerHTML = `
    <div class="evo-box">
      <div class="evo-title">✨ 伙伴进化！✨</div>
      <div class="evo-fig">
        ${comp.image ? `<img src="${assetUrl(comp.image)}" alt="">` : '<div class="comp-noimg big">🐛</div>'}
        <div class="evo-ring"></div>
      </div>
      <div class="evo-name">${esc(comp.name_zh || '')} <span class="la">${esc(comp.name_latin || '')}</span></div>
      <div class="evo-stage">${esc(fromStage || '')} ➜ <b>${esc(toStage || comp.stage)}</b> · Lv.${comp.level}</div>
      <p class="evo-desc">随着训练积累，它完成了蜕变，属性全面提升！继续答题让它迈向完全体吧。</p>
      <button class="btn primary" id="evoClose">太棒了！</button>
    </div>`;
  document.body.appendChild(ov);
  spawnParticles(ov.querySelector('.evo-fig'), '✨', 16);
  $('#evoClose').onclick = () => ov.remove();
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  if (state.view === 'growth') renderCompanion();
}

/* ---------- 成长 ---------- */
function renderGrowth() {
  const u = state.user;
  const total = state.stats.species || 0;
  const mastered = u.mastered || 0;
  const acc = u.accuracy;

  const ring = (pct, label) => `
    <div class="ring">
      <svg width="74" height="74">
        <circle cx="37" cy="37" r="31" fill="none" stroke="#ebe5d8" stroke-width="8"/>
        <circle cx="37" cy="37" r="31" fill="none" stroke="#3f6b4a" stroke-width="8"
                stroke-dasharray="${(pct/100)*194.8} 194.8" stroke-linecap="round"/>
      </svg>
      <span class="ring-txt">${label}</span>
    </div>`;

  $('#growthGrid').innerHTML = `
    <div class="growth-card">
      <h4>掌握进度</h4>
      <div class="ring-row">
        ${ring(total ? (mastered/total)*100 : 0, `${mastered}`)}
        <div style="font-size:12.5px;color:var(--ink-2);line-height:1.8">
          已掌握 <b>${mastered}</b> / ${total} 种<br>
          等级 <b>Lv.${u.level}</b><br>
          连对 <b>${u.streak}</b> 次
        </div>
      </div>
    </div>

    <div class="growth-card">
      <h4>正确率</h4>
      <div class="ring-row">
        ${ring(acc ?? 0, acc === null ? '—' : acc + '%')}
        <div style="font-size:12.5px;color:var(--ink-2);line-height:1.8">
          已作答 <b>${u.total_answered || 0}</b> 题<br>
          累计 <b>${u.xp}</b> XP
        </div>
      </div>
    </div>

    <div class="growth-card title-card">
      <h4>称号</h4>
      <div class="title-now">
        <span class="title-badge r${u.title_rank || 1}">${esc(u.title || '初识博物')}</span>
        <span class="title-xp">${u.xp} XP</span>
      </div>
      <div class="title-progress">
        <div class="tp-track"><i style="width:${u.title_progress ?? 0}%"></i></div>
        <div class="tp-label">${u.title_rank >= u.title_tiers
          ? '已达最高称号'
          : `距离「${esc(u.next_title)}」还差 ${Math.max(0, (u.next_title_xp || 0) - u.xp)} XP`}</div>
      </div>
      <div class="title-tiers">
        ${[[0, '初识博物'], [100, '博物爱好者'], [300, '博物小咖'], [700, '博物大咖']]
          .map(([th, nm], i) => `
            <div class="tier ${u.xp >= th ? 'on' : ''} r${i + 1}">
              <span class="tier-dot"></span>
              <span class="tier-nm">${nm}</span>
              <span class="tier-xp">${th} XP</span>
            </div>`).join('')}
      </div>
    </div>`;

  const achs = [
    ['🌱', '初出茅庐', '完成第一道题', u.total_answered >= 1],
    ['🔥', '连击达人', '连续答对 5 题', u.streak >= 5],
    ['🎯', '百发百中', '正确率 100%', (acc ?? 0) >= 100],
    ['📚', '博览群书', '掌握 50 个种', mastered >= 50],
    ['🏆', '博物大家', '掌握 200 个种', mastered >= 200],
    ['🔬', '显微观察者', '完成 100 道题', (u.total_answered || 0) >= 100],
  ];
  $('#achGrid').innerHTML = achs.map(([ic, nm, ds, on]) => `
    <div class="ach ${on ? 'on' : ''}">
      <div class="icon">${ic}</div>
      <div class="nm">${nm}</div>
      <div class="ds">${ds}</div>
    </div>`).join('');
}

/* ---------- 视图切换 ---------- */
function switchView(v) {
  state.view = v;
  $$('.tab').forEach(t => t.classList.toggle('active', t.dataset.view === v));
  $$('.view').forEach(s => s.classList.toggle('hidden', s.id !== 'view-' + v));

  if (v === 'home') refreshLibrary();   // 切回图鉴库时同步最新入库结果
  if (v === 'train' && !state.quiz) loadQuiz();
  if (v === 'growth') { loadUser().then(renderCompanion); renderGrowth(); renderExpeditionMap(); loadCollection(); }
  if (v === 'ingest') { loadBooks(); loadLibrary(); loadTasks(); }
}

async function loadUser() {
  try {
    const u = await api('/api/user?name=' + encodeURIComponent(state.user.name));
    Object.assign(state.user, u);
    updateUserChip();
  } catch (e) { /* 忽略 */ }
}

/* ============================================================
   图鉴入库
   ============================================================ */

const ING = {
  file: null,
  timer: null,
};

function fmtSize(bytes) {
  if (!bytes) return '-';
  const u = ['B', 'KB', 'MB', 'GB'];
  let i = 0, n = bytes;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i ? 1 : 0)} ${u[i]}`;
}

function fmtTime(ts) {
  if (!ts) return '-';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/* ---------- 上传 ---------- */
function setupUpload() {
  const input = $('#fileInput');
  const drop = $('#fileDrop');
  const btn = $('#btnUpload');

  const pick = f => {
    if (!f) return;
    if (!f.name.toLowerCase().endsWith('.pdf')) {
      alert('只接受 PDF 文件');
      return;
    }
    ING.file = f;
    $('.drop-text', drop).textContent = f.name;
    $('.drop-hint', drop).textContent = `大小 ${fmtSize(f.size)}`;
    btn.disabled = false;
    setUploadStatus(`已选择「${f.name}」，点击「上传并开始入库」提交`, 'idle');
    // 自动填充书名（用户没填的话）
    if (!$('#upTitle').value) {
      $('#upTitle').placeholder = ING.file.name.replace(/\.pdf$/i, '');
    }
  };

  input.onchange = () => pick(input.files[0]);

  ['dragenter', 'dragover'].forEach(ev =>
    drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(ev =>
    drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove('over'); }));
  drop.addEventListener('drop', e => {
    const f = e.dataTransfer?.files?.[0];
    if (f) pick(f);
  });

  btn.onclick = async () => {
    if (!ING.file) {
      setUploadStatus('请先选择或拖入一个 PDF 文件', 'err');
      input.click();
      return;
    }
    const sent = ING.file;
    btn.disabled = true;
    btn.textContent = '上传中…';
    setUploadStatus(`正在上传「${sent.name}」（${fmtSize(sent.size)}）…`, 'busy');
    try {
      const fd = new FormData();
      fd.append('file', sent);
      fd.append('title', $('#upTitle').value || '');
      fd.append('authors', $('#upAuthors').value || '');
      fd.append('pages', $('#upPages').value || '');
      const r = await fetch('/api/ingest/upload', { method: 'POST', body: fd });
      const j = await r.json();
      if (j.error) throw new Error(j.error);
      ING.file = null;
      input.value = '';
      $('.drop-text', drop).textContent = '点击选择 PDF，或把文件拖到这里';
      $('.drop-hint', drop).textContent = '扫描版图鉴同样支持（本地 OCR，无需联网）';
      $('#upTitle').value = '';
      $('#upAuthors').value = '';
      $('#upPages').value = '';
      setUploadStatus(
        `已上传「${sent.name}」，已加入处理队列。` +
        `扫描版图鉴 OCR 较慢（每页数秒），进度见下方「⑤ 处理队列」。`,
        'ok');
      loadTasks();
      const panel = $('#taskList');
      if (panel) panel.scrollIntoView({ behavior: 'smooth', block: 'center' });
    } catch (e) {
      setUploadStatus('上传失败：' + e.message, 'err');
      alert('上传失败：' + e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = '上传并开始入库';
    }
  };
}

function setUploadStatus(msg, kind) {
  const el = $('#uploadStatus');
  if (!el) return;
  el.hidden = false;
  el.className = 'upload-status' + (kind ? ' ' + kind : '');
  el.textContent = msg;
}

/* ---------- 扫描本机目录 ---------- */
async function scanFolder() {
  const folder = $('#scanFolder').value.trim();
  const el = $('#scanResult');
  el.innerHTML = '<div class="hint">扫描中…</div>';
  try {
    const j = await api(`/api/ingest/scan?folder=${encodeURIComponent(folder)}`);
    if (!j.files.length) {
      el.innerHTML = '<div class="hint">该目录下没有 PDF 文件</div>';
      return;
    }
    el.innerHTML = j.files.map(f => {
      const badge = f.ingested
        ? '<span class="tag ok">已入库</span>'
        : '<span class="tag">未入库</span>';
      const disabled = f.ingested ? 'disabled' : '';
      return `
        <div class="scan-item">
          <div class="si-main">
            <div class="si-name">${esc(f.name)} ${badge}</div>
            <div class="si-meta">${fmtSize(f.size)} · 推断书名「${esc(f.guess_title)}」${
              f.guess_authors ? ' · 作者「' + esc(f.guess_authors) + '」' : ''}</div>
          </div>
          <button class="btn small" data-path="${esc(f.path)}"
                  data-title="${esc(f.guess_title)}"
                  data-authors="${esc(f.guess_authors || '')}" ${disabled}>导入</button>
        </div>`;
    }).join('');

    $$('#scanResult .btn').forEach(b => {
      b.onclick = async () => {
        b.disabled = true;
        b.textContent = '启动中…';
        try {
          await apiPost('/api/ingest/start', {
            pdf: b.dataset.path,
            title: b.dataset.title,
            authors: b.dataset.authors,
          });
          loadTasks();
          b.textContent = '已启动';
        } catch (e) {
          alert('启动失败：' + e.message);
          b.disabled = false;
          b.textContent = '导入';
        }
      };
    });
  } catch (e) {
    el.innerHTML = `<div class="hint err">扫描失败：${esc(e.message)}</div>`;
  }
}

/* ---------- 增量库总览 ---------- */
const MATCH_LABEL = {
  key_exact: '身份键精确',
  latin_exact: '学名精确',
  latin_alias: '学名异名',
  zh_exact: '中文名精确',
  zh_fuzzy: '中文名近似',
  latin_fuzzy: '学名近似',
};

async function loadLibrary() {
  const tEl = $('#libTotals');
  const bEl = $('#libBooks');
  const mEl = $('#libMerges');
  try {
    const j = await api('/api/ingest/library');
    const t = j.totals || {};

    tEl.innerHTML = `
      <div class="lt-card">
        <span class="lt-num">${t.books || 0}</span>
        <span class="lt-label">已入库图鉴</span>
      </div>
      <div class="lt-card">
        <span class="lt-num">${t.species || 0}</span>
        <span class="lt-label">物种</span>
      </div>
      <div class="lt-card">
        <span class="lt-num">${t.genera || 0}</span>
        <span class="lt-label">属</span>
      </div>
      <div class="lt-card">
        <span class="lt-num">${t.characters || 0}</span>
        <span class="lt-label">识别特征</span>
      </div>
      <div class="lt-card">
        <span class="lt-num">${t.images || 0}</span>
        <span class="lt-label">图片</span>
      </div>
      <div class="lt-card">
        <span class="lt-num">${t.plates || 0}</span>
        <span class="lt-label">图版</span>
      </div>
      <div class="lt-card ${t.multi_book_species ? 'hl' : ''}">
        <span class="lt-num">${t.multi_book_species || 0}</span>
        <span class="lt-label">多书互证物种</span>
      </div>
      <div class="lt-card">
        <span class="lt-num">${t.aliases || 0}</span>
        <span class="lt-label">学名别名</span>
      </div>`;

    bEl.innerHTML = (j.books || []).map(b => `
      <div class="lib-book">
        <div class="lb-head">
          <span class="lb-title">${esc(b.title)}</span>
          ${b.page_count ? `<span class="lb-pages">${b.page_count} 页</span>` : ''}
        </div>
        <div class="lb-meta">${b.authors ? esc(b.authors) : '作者未录'}${
          b.publisher ? ' · ' + esc(b.publisher) : ''}${
          b.year ? ' · ' + b.year : ''}</div>
        <div class="lb-bar">
          <i style="width:${b.taxa ? Math.min(100, b.taxa / Math.max(1, t.species) * 100) : 0}%"></i>
        </div>
        <div class="lb-stats">
          <span><b>${b.taxa || 0}</b> 种</span>
          <span><b>${b.chars || 0}</b> 特征</span>
          <span><b>${b.images || 0}</b> 图</span>
          <span><b>${b.plates || 0}</b> 图版</span>
        </div>
      </div>`).join('') || '<div class="hint">还没有导入任何图鉴</div>';

    mEl.innerHTML = (j.merges || []).length ? (j.merges || []).map(m => `
      <div class="merge-item">
        <span class="mi-name">${esc(m.name_zh || m.incoming || '')}</span>
        <span class="mi-latin">${esc(m.name_latin || '')}</span>
        <span class="tag ${m.action}">${MATCH_LABEL[m.match_type] || m.match_type}</span>
        <span class="mi-score">${Math.round((m.score || 0) * 100)}%</span>
        <span class="mi-book">${esc(m.book || '')}</span>
      </div>`).join('') : '<div class="hint">还没有合并记录</div>';
  } catch (e) {
    const msg = `<div class="hint err">读取失败：${esc(e.message)}</div>`;
    tEl.innerHTML = msg; bEl.innerHTML = ''; mEl.innerHTML = '';
  }
}

/* ---------- 书目 ---------- */
async function loadBooks() {
  const el = $('#bookList');
  try {
    const j = await api('/api/ingest/books');
    if (!j.books.length) {
      el.innerHTML = '<div class="hint">还没有导入任何图鉴</div>';
      return;
    }
    el.innerHTML = j.books.map(b => `
      <div class="book-item">
        <div class="bi-main">
          <div class="bi-title">${esc(b.title)}</div>
          <div class="bi-meta">
            ${b.authors ? esc(b.authors) + ' · ' : ''}${b.year || ''}${
              b.publisher ? ' · ' + esc(b.publisher) : ''}
            ${b.page_count ? ' · ' + b.page_count + ' 页' : ''}
          </div>
        </div>
        <div class="bi-stats">
          <span><b>${b.taxa}</b> 种</span>
          <span><b>${b.chars}</b> 特征</span>
          <span><b>${b.imgs}</b> 图</span>
        </div>
        <button class="btn ghost sm" data-view-book="${b.id}"
                data-title="${esc(b.title)}" title="翻阅这本图鉴的内容">
          浏览内容
        </button>
        <button class="btn danger sm" data-delete-book="${b.id}"
                data-title="${esc(b.title)}"
                title="删除整本图鉴：独有物种及图片一并删除，多书共有物种保留">
          删除图鉴
        </button>
      </div>`).join('');
    $$('[data-delete-book]', el).forEach(btn => {
      btn.onclick = async () => {
        const bid = Number(btn.dataset.deleteBook);
        const title = btn.dataset.title || '';
        if (!confirm(`确定要删除图鉴「${title}」吗？\n\n该书独有的物种、特征、图片与相关题目将一并从图鉴库移除；多本书共有的物种会保留。\n\n此操作不可撤销（删除前会自动备份数据库）。`)) return;
        btn.disabled = true;
        btn.textContent = '删除中…';
        try {
          const j = await apiPost('/api/ingest/delete-book', { id: bid });
          if (j.error) throw new Error(j.error);
          alert(`已删除图鉴「${title}」，移除独有物种 ${j.taxa_removed || 0} 种，清理图片文件 ${j.files_removed || 0} 个。`);
          loadBooks(); loadLibrary(); loadTaxa(); loadTrainFilters(); loadStats();
        } catch (e) {
          alert('删除失败：' + e.message);
          btn.disabled = false;
          btn.textContent = '删除图鉴';
        }
      };
    });
    $$('[data-view-book]', el).forEach(btn => {
      btn.onclick = () => openBookView(Number(btn.dataset.viewBook));
    });
  } catch (e) {
    el.innerHTML = `<div class="hint err">读取失败：${esc(e.message)}</div>`;
  }
}

/* ---------- 图鉴内容浏览 ----------
   入库后的整本图鉴可以翻阅：物种名录 / 图版页 / 标本图。
   用户不需要"记住"某本书入库过什么，在这里能直接核对内容。
*/
const BKVIEW = { data: null, tab: 'species' };

async function openBookView(bid) {
  const ov = $('#bookViewOverlay');
  const body = $('#bkviewBody');
  ov.classList.remove('hidden');
  $('#bkviewTitle').textContent = '载入中…';
  $('#bkviewSub').textContent = '';
  body.innerHTML = '<div class="hint">正在读取图鉴内容…</div>';
  BKVIEW.tab = 'species';
  $$('.bkview-tab', ov).forEach(t =>
    t.classList.toggle('active', t.dataset.bk === 'species'));
  try {
    BKVIEW.data = await api('/api/ingest/book-view?id=' + bid);
    if (BKVIEW.data.error) throw new Error(BKVIEW.data.error);
    renderBookView();
  } catch (e) {
    body.innerHTML = `<div class="hint err">读取失败：${esc(e.message)}</div>`;
  }
}

function renderBookView() {
  const d = BKVIEW.data;
  if (!d) return;
  const b = d.book || {};
  $('#bkviewTitle').textContent = b.title || '图鉴浏览';
  $('#bkviewSub').textContent = [
    b.authors, b.year, b.publisher,
    b.page_count ? b.page_count + ' 页' : null,
  ].filter(Boolean).join(' · ');

  const tabs = $$('.bkview-tab');
  tabs.forEach(t => {
    t.textContent = t.dataset.bk === 'species'
      ? `物种名录（${(d.species || []).length}）`
      : t.dataset.bk === 'plates'
        ? `图版页（${(d.plates || []).filter(p => p.file).length}）`
        : `标本图（${(d.images || []).length}）`;
  });

  const body = $('#bkviewBody');
  if (BKVIEW.tab === 'species') {
    body.innerHTML = (d.species || []).length
      ? `<div class="bkv-grid">` + d.species.map(s => `
          <div class="bkv-card" data-taxon="${s.id}">
            <div class="bkv-thumb" data-zoom-src="${s.img ? esc(assetUrl(s.img)) : ''}" ${s.img
              ? `style="background-image:url('${assetUrl(s.img)}')"`
              : ''}>${s.img ? '' : '🪲'}</div>
            <div class="bkv-cap">
              <div class="bkv-zh">${esc(s.name_zh || '—')}</div>
              <div class="bkv-la">${esc(s.name_latin || '')}</div>
              <div class="bkv-meta">${esc(s.order_zh || '')}${
                s.chars ? ` · ${s.chars} 特征` : ''}</div>
            </div>
          </div>`).join('') + `</div>`
      : '<div class="hint">这本图鉴没有解析出物种名录（可能是纯图版页或扫描质量问题）。</div>';
    $$('.bkv-card', body).forEach(c => {
      c.onclick = () => {
        $('#bookViewOverlay').classList.add('hidden');
        switchView('home');
        selectTaxon(Number(c.dataset.taxon));
      };
      const thumb = $('.bkv-thumb', c);
      if (thumb && thumb.dataset.zoomSrc) {
        thumb.style.cursor = 'zoom-in';
        thumb.onclick = (e) => {
          e.stopPropagation();
          const name = $('.bkv-zh', c).textContent;
          openLightbox(thumb.dataset.zoomSrc, name);
        };
      }
    });
  } else if (BKVIEW.tab === 'plates') {
    const plates = (d.plates || []).filter(p => p.file);
    body.innerHTML = plates.length
      ? `<div class="bkv-plates">` + plates.map(p => `
          <figure class="bkv-plate" data-src="${esc(p.file)}">
            <img src="${assetUrl(p.file)}" alt="第 ${p.book_page} 页" loading="lazy">
            <figcaption>第 ${p.book_page} 页</figcaption>
          </figure>`).join('') + `</div>`
      : '<div class="hint">这本图鉴还没有可显示的图版页（入库时未切出整版图）。</div>';
    $$('.bkv-plate img', body).forEach(img => {
      img.onclick = () => openLightbox(img.src, img.alt);
    });
  } else {
    body.innerHTML = (d.images || []).length
      ? `<div class="bkv-imgs">` + d.images.map(im => `
          <figure class="bkv-img" data-taxon="${im.taxon_id}">
            <img src="${assetUrl(im.file_path)}" alt="${esc(im.name_zh || '')}" loading="lazy">
            <figcaption>${esc(im.name_zh || '')}</figcaption>
          </figure>`).join('') + `</div>`
      : '<div class="hint">这本图鉴还没有挂到物种的单张标本图。</div>';
    $$('.bkv-img', body).forEach(f => {
      const img = $('img', f);
      if (img) {
        img.onclick = (e) => {
          e.stopPropagation();
          openLightbox(img.src, img.alt);
        };
      }
      f.onclick = () => {
        $('#bookViewOverlay').classList.add('hidden');
        switchView('home');
        selectTaxon(Number(f.dataset.taxon));
      };
    });
  }
  bindImageZoom(body);
}

/* ---------- 任务队列 ---------- */
const TASK_LABEL = {
  queued: '排队中', running: '处理中', done: '已完成', failed: '失败',
  interrupted: '已中断', cancelled: '已取消'
};

/* 旧版打包任务的原始报错含乱码命令行，翻译为可读中文（根因已修，续跑即可） */
function friendlyTaskError(t) {
  const raw = t.error || '';
  if (raw.includes('unrecognized arguments') || raw.includes('ingest_engine.py --pdf')
      || raw.includes('process_book.py --pdf')) {
    return '启动失败：旧版打包程序的入库子进程入口错误（并非图鉴文件问题），已修复。请点「续跑」重新入库。';
  }
  if (raw.includes('file is not a database') || raw.includes('database disk image is malformed')) {
    return '失败原因：图鉴库数据库文件损坏（多因同步盘同步了 -wal/-shm 临时文件造成冲突）。新版已改用同步安全的存储模式，并已自动恢复数据库；请点「续跑」重试。';
  }
  if (raw.includes('PermissionError')) {
    return '失败原因：文件被占用或无权访问（可能有其他程序打开了 PDF 或数据库文件）。请关闭占用该文件的程序后点「续跑」。';
  }
  if (raw.includes('FileNotFoundError')) {
    return '失败原因：找不到所需文件（PDF 或数据库路径不存在），请确认文件未被移动后重试。';
  }
  if (raw.includes('MemoryError')) {
    return '失败原因：内存不足，入库进程被终止。可尝试页数较少的文件，或重启软件后重试。';
  }
  if (raw.includes('EOFError')) {
    return '失败原因：PDF 文件读取中断，可能文件不完整或已损坏，请重新上传完整的 PDF。';
  }
  return raw;
}

function taskProgress(t) {
  const done = Number(t.pages_done) || 0;
  const total = Number(t.pages_total) || 0;
  if (total > 0) {
    const pct = Math.min(100, Math.round(done * 100 / total));
    return { pct, label: `第 ${done} / ${total} 页 · ${pct}%` };
  }
  if (t.status === 'done') return { pct: 100, label: '已完成 100%' };
  if (t.status === 'queued') return { pct: 0, label: '排队中…' };
  return null;
}

async function loadTasks() {
  const el = $('#taskList');
  try {
    const j = await api('/api/ingest/tasks');
    if (!j.tasks.length) {
      el.innerHTML = '<div class="hint">暂无任务</div>';
      return;
    }
    el.innerHTML = j.tasks.map(t => {
      const st = t.stats;
      let extra = '';
      if (st) {
        extra = `<span><b>${st.species || 0}</b> 种</span>
                 <span><b>${st.chars || 0}</b> 特征</span>
                 <span><b>${st.plates || 0}</b> 图版</span>
                 <span><b>${st.images || 0}</b> 单图</span>`;
      }
      const canResume = ['failed', 'interrupted', 'cancelled'].includes(t.status);
      const canCancel = t.status === 'running';
      const prog = taskProgress(t);
      const errMsg = (t.status === 'failed' || t.status === 'interrupted')
        ? friendlyTaskError(t) : '';
      return `
        <div class="task-item ${t.status}">
          <div class="ti-head">
            <span class="dot ${t.status}"></span>
            <span class="ti-title">${esc(t.title)}</span>
            <span class="tag ${t.status}">${TASK_LABEL[t.status] || t.status}</span>
            <span class="ti-time">${fmtTime(t.created_at)}</span>
            ${canResume ? `<button class="btn ghost sm ti-act" data-resume="${t.id}">续跑</button>` : ''}
            ${canCancel ? `<button class="btn ghost sm ti-act" data-cancel="${t.id}">取消</button>` : ''}
          </div>
          ${prog ? `<div class="ti-progress"><div class="ti-track"><i style="width:${prog.pct}%"></i></div><span class="ti-plabel">${esc(prog.label)}</span></div>` : ''}
          ${errMsg ? `<div class="ti-error">${esc(errMsg)}</div>` : ''}
          <div class="ti-log">${esc(t.progress || friendlyTaskError(t) || '')}</div>
          ${extra ? `<div class="ti-stats">${extra}</div>` : ''}
        </div>`;
    }).join('');

    // 续跑 / 取消按钮
    $$('.ti-act', el).forEach(b => {
      b.onclick = async () => {
        if (b.dataset.resume) {
          await apiPost('/api/ingest/resume', { id: b.dataset.resume });
        } else if (b.dataset.cancel) {
          await apiPost('/api/ingest/cancel', { id: b.dataset.cancel });
        }
        loadTasks();
      };
    });

    // 有任务在跑就继续轮询
    const busy = j.tasks.some(t => t.status === 'running' || t.status === 'queued');
    clearTimeout(ING.timer);
    if (busy) ING.timer = setTimeout(loadTasks, 3000);
    else {
      loadBooks(); loadLibrary();
      refreshLibrary();   // 入库结束：图鉴库/统计/筛选下拉同步刷新
    }
  } catch (e) {
    el.innerHTML = `<div class="hint err">读取失败：${esc(e.message)}</div>`;
  }
}

/* ---------- 图片放大查看器 ----------
   点击任意图片放大：滚轮缩放、拖拽平移、双击还原、Esc 关闭。
*/
const LB = { scale: 1, tx: 0, ty: 0, dragging: false, sx: 0, sy: 0, ox: 0, oy: 0 };

function openLightbox(src, caption = '') {
  const box = $('#imgLightbox');
  const img = $('#lbImage');
  if (!box || !img || !src) return;
  img.src = src;  // 调用方已通过 assetUrl() 转换
  img.alt = caption || '放大图片';
  $('#lbCaption').textContent = caption || '';
  lbReset();
  box.classList.remove('hidden');
}

function closeLightbox() {
  const box = $('#imgLightbox');
  if (box) box.classList.add('hidden');
}

function lbApply() {
  const img = $('#lbImage');
  if (img) img.style.transform = `translate(${LB.tx}px, ${LB.ty}px) scale(${LB.scale})`;
  const el = $('#lbScale');
  if (el) el.textContent = Math.round(LB.scale * 100) + '%';
}

function lbZoom(factor, cx, cy) {
  const old = LB.scale;
  const next = Math.min(6, Math.max(0.25, old * factor));
  if (cx !== undefined) {
    LB.tx = cx - (cx - LB.tx) * (next / old);
    LB.ty = cy - (cy - LB.ty) * (next / old);
  }
  LB.scale = next;
  lbApply();
}

function lbReset() {
  LB.scale = 1; LB.tx = 0; LB.ty = 0;
  lbApply();
}

function setupLightbox() {
  const box = $('#imgLightbox');
  if (!box) return;
  const stage = $('#lbStage');
  const img = $('#lbImage');

  $('#lbClose').onclick = closeLightbox;
  $('#lbZoomIn').onclick = () => lbZoom(1.3);
  $('#lbZoomOut').onclick = () => lbZoom(1 / 1.3);
  $('#lbReset').onclick = lbReset;

  // 点击背景关闭（点击图片本身不关闭）
  box.addEventListener('click', (e) => {
    if (e.target === box || e.target === stage) closeLightbox();
  });

  // 滚轮：以鼠标位置为中心缩放
  stage.addEventListener('wheel', (e) => {
    e.preventDefault();
    const r = stage.getBoundingClientRect();
    lbZoom(e.deltaY < 0 ? 1.15 : 1 / 1.15, e.clientX - r.left - r.width / 2,
           e.clientY - r.top - r.height / 2);
  }, { passive: false });

  // 双击：放大/还原切换
  stage.addEventListener('dblclick', () => { if (LB.scale === 1) lbZoom(2); else lbReset(); });

  // 拖拽平移
  stage.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    LB.dragging = true;
    LB.sx = e.clientX; LB.sy = e.clientY;
    LB.ox = LB.tx; LB.oy = LB.ty;
    stage.classList.add('dragging');
    stage.setPointerCapture(e.pointerId);
  });
  stage.addEventListener('pointermove', (e) => {
    if (!LB.dragging) return;
    LB.tx = LB.ox + (e.clientX - LB.sx);
    LB.ty = LB.oy + (e.clientY - LB.sy);
    lbApply();
  });
  const endDrag = () => { LB.dragging = false; stage.classList.remove('dragging'); };
  stage.addEventListener('pointerup', endDrag);
  stage.addEventListener('pointercancel', endDrag);

  document.addEventListener('keydown', (e) => {
    if (box.classList.contains('hidden')) return;
    if (e.key === 'Escape') { e.preventDefault(); closeLightbox(); }
    else if (e.key === '+' || e.key === '=') { e.preventDefault(); lbZoom(1.3); }
    else if (e.key === '-') { e.preventDefault(); lbZoom(1 / 1.3); }
    else if (e.key === '0') { e.preventDefault(); lbReset(); }
  });
}

// 给容器内所有图片绑定「点击放大」，不干扰已有的图鉴卡片跳转逻辑
function bindImageZoom(container) {
  if (!container) return;
  container.querySelectorAll('img').forEach(img => {
    if (img.dataset.zoomBound) return;
    img.dataset.zoomBound = '1';
    img.style.cursor = 'zoom-in';
    img.addEventListener('click', (e) => {
      e.stopPropagation();
      e.preventDefault();
      openLightbox(img.dataset.zoomSrc || img.src, img.alt || img.title || '');
    }, true);
  });
}

/* ---------- 物种查询（多条件组合） ---------- */
const QF = { loaded: false };

async function loadQueryFilters() {
  if (QF.loaded) return;
  try {
    const d = await api('/api/query/filters');
    const fill = (sel, rows, label) => {
      if (!sel) return;
      sel.innerHTML = '<option value="">全部' + label + '</option>' +
        rows.map(r => `<option value="${r.id}">${esc(r.name_zh) || esc(r.name_latin)}</option>`).join('');
    };
    fill($('#qOrder'), d.orders, '目');
    fill($('#qFamily'), d.families, '科');
    const gen = $('#qGenus');
    if (gen) gen.innerHTML = '<option value="">全部属</option>' +
      d.genera.map(g => `<option value="${g.id}">${esc(g.name_zh || g.name_latin)}</option>`).join('');
    const bk = $('#qBook');
    if (bk) bk.innerHTML = '<option value="">全部图鉴</option>' +
      d.books.map(b => `<option value="${b.id}">${esc(b.title)}</option>`).join('');
    QF.loaded = true;
  } catch (e) { console.warn('query filters', e); }
}

async function runQuery() {
  const box = $('#qResults');
  const count = $('#qCount');
  if (!box) return;
  const params = new URLSearchParams();
  const map = { q: '#qName', order: '#qOrder', family: '#qFamily', genus: '#qGenus',
                book: '#qBook', char: '#qChar', dist: '#qDist' };
  for (const [key, sel] of Object.entries(map)) {
    const el = $(sel);
    if (el && el.value.trim()) params.set(key, el.value.trim());
  }
  box.innerHTML = '<div class="hint">查询中…</div>';
  count.textContent = '';
  try {
    const d = await api('/api/query/species?' + params.toString());
    count.textContent = `找到 ${d.count} 种`;
    if (!d.items.length) {
      box.innerHTML = '<div class="hint">没有符合条件的物种，试试放宽筛选条件。</div>';
      return;
    }
    box.innerHTML = d.items.map(it => `
      <div class="qr-item" data-taxon="${it.id}">
        <div class="qr-thumb" ${it.image
          ? `style="background-image:url('${assetUrl(it.image)}')"` : ''}>${it.image ? '' : '🪲'}</div>
        <div class="qr-main">
          <div class="qr-zh">${esc(it.name_zh || '—')}</div>
          <div class="qr-la">${esc(it.name_latin || '')}</div>
          <div class="qr-meta">${it.n_chars || 0} 条特征${it.distribution_cn ? ' · ' + esc(it.distribution_cn) : ''}${it.habitat ? ' · ' + esc(it.habitat) : ''}</div>
        </div>
        <div class="qr-go">查看详情 →</div>
      </div>`).join('');
    $$('.qr-item', box).forEach(el => {
      el.onclick = () => {
        switchView('home');
        selectTaxon(Number(el.dataset.taxon));
        const panel = $('#detailPanel');
        if (panel) setTimeout(() => panel.scrollIntoView({ behavior: 'smooth', block: 'center' }), 150);
      };
    });
  } catch (e) {
    count.textContent = '';
    box.innerHTML = `<div class="hint err">查询失败：${esc(e.message)}</div>`;
  }
}

/* ---------- 初始化 ---------- */
function init() {
  $$('.tab').forEach(t => { t.onclick = () => switchView(t.dataset.view); });
  setupLightbox();

  // 物种查询面板
  const qp = $('#queryPanel');
  if (qp) {
    qp.addEventListener('toggle', () => { if (qp.open) loadQueryFilters(); });
    $('#qSearch').onclick = runQuery;
    $('#qReset').onclick = () => {
      $$('.query-form input, .query-form select').forEach(el => { el.value = ''; });
      $('#qResults').innerHTML = '';
      $('#qCount').textContent = '';
    };
    $$('.query-form input', qp).forEach(el => {
      el.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); runQuery(); } };
    });
  }

  let t = null;
  $('#searchInput').oninput = () => {
    clearTimeout(t);
    t = setTimeout(loadTaxa, 260);
  };
  $('#rankFilter').onchange = loadTaxa;
  if ($('#bookFilter')) $('#bookFilter').onchange = loadTaxa;

  // 图鉴内容浏览浮层
  const bkOv = $('#bookViewOverlay');
  if (bkOv) {
    $('#bkviewClose').onclick = () => bkOv.classList.add('hidden');
    bkOv.onclick = (e) => { if (e.target === bkOv) bkOv.classList.add('hidden'); };
    $$('.bkview-tab', bkOv).forEach(t => {
      t.onclick = () => {
        BKVIEW.tab = t.dataset.bk;
        $$('.bkview-tab', bkOv).forEach(x =>
          x.classList.toggle('active', x === t));
        renderBookView();
      };
    });
  }

  $('#taxonGrid').onclick = (e) => {
    const card = e.target.closest('.card');
    if (card) selectTaxon(Number(card.dataset.id));
  };

  $('#trainScope').onchange = loadQuiz;
  $('#trainDiff').onchange = loadQuiz;
  $('#trainQType').onchange = loadQuiz;
  if ($('#trainBook')) $('#trainBook').onchange = loadQuiz;
  if ($('#trainOrder')) $('#trainOrder').onchange = loadQuiz;
  $('#btnSkip').onclick = () => {
    // 考察中途跳过：不记对错，直接进入下一题
    const nextBtn = $('#btnNext');
    if (nextBtn) nextBtn.hidden = true;
    if (state.expedition && state.expedition.running) {
      if (!maybeAdvanceExpedition()) loadQuiz();
      return;
    }
    loadQuiz();
  };
  $('#btnHint').onclick = () => {
    const fb = $('#qFeedback');
    fb.className = 'q-feedback show';
    fb.style.background = 'var(--amber-lt)';
    fb.style.borderLeft = '3px solid var(--amber)';
    fb.innerHTML = '提示：注意体色、斑纹位置与鞘翅/翅脉等诊断性特征。相同属的种往往体型相近而细节不同。';
  };

  $('#userName').onchange = (e) => {
    state.user.name = e.target.value.trim() || '采集者';
    loadUser();
  };

  // 入库相关
  setupUpload();
  $('#btnScan').onclick = scanFolder;
  $('#scanFolder').onkeydown = e => { if (e.key === 'Enter') scanFolder(); };
  if ($('#btnRefreshLib')) $('#btnRefreshLib').onclick = refreshLibrary;

  loadStats();
  loadTaxa();
  loadUser();
  loadTrainFilters();
  // 显示程序版本（来自后端 /api/version，与本地 exe 版本一致）
  api('/api/version').then(v => {
    const el = $('#appVersion');
    if (el) el.textContent = 'v' + v.version;
  }).catch(() => {});
}

async function loadTrainFilters() {
  const bookSel = $('#trainBook');
  const orderSel = $('#trainOrder');
  if (!bookSel && !orderSel) return;
  try {
    const j = await api('/api/meta/filters');
    if (bookSel) {
      // 所有已入库图鉴都要能选（不能只显示有题的），
      // 否则新入库的书在训练场里"看不见"；没有题的会由 loadQuiz 给出明确提示。
      bookSel.innerHTML = '<option value="">全部图鉴</option>' +
        j.books.map(b =>
          `<option value="${b.id}">${esc(b.title)}${
            b.questions > 0 ? `（${b.questions} 题）` : '（暂无题目）'
          }</option>`
        ).join('');
    }
    if (orderSel) {
      orderSel.innerHTML = '<option value="">全部分类</option>' +
        j.orders.filter(o => o.questions > 0).map(o =>
          `<option value="${o.id}">${esc(o.name_zh)}（${o.questions} 题）</option>`
        ).join('');
    }
    const bookFilter = $('#bookFilter');
    if (bookFilter) {
      bookFilter.innerHTML = '<option value="">全部图鉴</option>' +
        j.books.map(b =>
          `<option value="${b.id}">${esc(b.title)}</option>`).join('');
    }
  } catch (e) {
    // 筛选加载失败不影响训练
  }
}

document.addEventListener('DOMContentLoaded', init);

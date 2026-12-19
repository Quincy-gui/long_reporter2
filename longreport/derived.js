'use strict'

// No master text or images enter the browser. Edit only the proposed titles and field labels.
function planRow(s) {
  const operations = [['keep','保留'],['revise','调整'],['drop','移除']]
  return `<section class="planRow" data-base="${esc(s.id)}">
    <div>
      <div class="line">
        ${s.id ? `<small>原第 ${esc(s.id)} 章 · ${esc(s.tables)} 表 · ${esc(s.images)} 图</small>
          <select class="planAction push" aria-label="章节处理方式">
            ${operations.map(([value, label]) =>
              `<option value="${value}" ${value === s.action ? 'selected' : ''}>${label}</option>`).join('')}
          </select>`
        : `${badge('approved','新增')}<button class="plain removeSection push">取消新增</button>`}
      </div>
      <input class="planTitle" aria-label="章名" placeholder="新章节名称" maxlength="160" value="${esc(s.title)}" ${s.action === 'drop' ? 'disabled' : ''}>
      <small class="planReason">${esc(s.reason)}</small>
    </div>
    <label>字段名 · 每行一个
      <textarea class="planFields" rows="3" placeholder="如 项目编号" ${s.action === 'drop' ? 'disabled' : ''}>${esc(s.fields.join('\n'))}</textarea>
      <small class="planHits">${s.hits?.length ? '资料同名字段　' + esc(s.hits.join('、')) : ''}</small>
    </label>
  </section>`
}

function showPlan(plan) {
  const url = path() + '/plan'
  const rows = () => [...document.querySelectorAll('#planRows .planRow')]
  const read = () => ({
    seq:plan.seq, revision:plan.revision, brief:$('#brief').value.trim(),
    sections:rows().map(row => ({
      id:Number(row.dataset.base), action:row.querySelector('.planAction')?.value || 'add',
      title:row.querySelector('.planTitle').value.trim(),
      fields:row.querySelector('.planFields').value.split('\n').map(s => s.trim()).filter(Boolean)
    }))
  })
  const savePlan = async confirmed => {
    const data = read()
    const removed = data.sections.filter(s => s.action === 'drop')
    const count = data.sections.length - removed.length
    const note = removed.length ? `\n将移除 ${removed.length} 章　${removed.map(s => s.title).join('、')}\n` : ''
    if (confirmed && !confirm(`确认使用这 ${count} 章？${note}\n请确认章名、字段名中没有旧项目内容。进入工作台后目录将锁定。`)) return
    const button = $(confirmed ? '#accept' : '#savePlan')
    const label = button.textContent
    button.textContent = confirmed ? '正在整理版式…' : '正在保存…'
    try {
      job = await request(url, {...data, confirmed})
      unsaved = false
      dialog.close()
      if (confirmed) await openJob(job.id)
    } finally {
      button.textContent = label
    }
  }
  modal('核对新课题目录', `<div id="plan">
    <div class="line"><b>${esc(job.lab)} · ${esc(job.topic)} · ${esc(job.name)}</b>
      <input type="file" id="planFiles" accept=".docx,.xlsx,.pptx,.pdf" multiple hidden>
      <button id="planAdd" class="push">补充资料</button></div>
    <details class="proof">
      <summary>母版　${esc(job.template)} · 本次资料 ${job.sources.length} 份</summary>
      ${job.sources.map(s => `<small>${esc(s.name)}</small>`).join('')}
    </details>
    ${warnings(job.warnings)}
    <label>需求备注（可选）
      <textarea id="brief" rows="2" maxlength="1200" placeholder="例如保留方法章节，添加复核说明">${esc(plan.brief)}</textarea>
    </label>
    ${features.llm ? '<button id="suggestPlan">按需求建议目录</button>' : ''}
    <div id="planNote" role="status">${esc(plan.notice)}</div>
    <p>借用版式会清空旧正文和图片。请检查章名与字段名，直接编辑或选择移除。新增章节至少填一个字段，仅支持文字。确认后目录锁定。</p>
    ${plan.available.length ? `<details class="proof"><summary>本次资料中还有 ${plan.available.length} 个可选字段</summary>
      <small>可复制到对应章节，每行一个</small>${esc(plan.available.join('、'))}</details>` : ''}
    <div id="planRows">${plan.sections.map(planRow).join('')}</div>
    <button id="addSection">＋ 新增章节</button>
  </div>`, '确认目录', () => savePlan(true))
  $('#accept').insertAdjacentHTML('beforebegin','<button id="savePlan">保存并退出</button>')
  $('#savePlan').onclick = () => run(() => savePlan(false))
  $('#cancel').textContent = '返回'
  dialog.oninput = event => {
    if (event.target.id === 'planFiles') return
    unsaved = true
    const row = event.target.closest('.planRow')
    if (!row) return
    if (event.target.matches('.planAction')) {
      for (const field of row.querySelectorAll('input,textarea')) field.disabled = event.target.value === 'drop'
      return
    }
    const action = row.querySelector('.planAction')
    if (action) action.value = 'revise'
    row.querySelector('.planReason').textContent = '已调整，保存后重新打开可查看同名字段。'
    row.querySelector('.planHits').textContent = ''
  }
  $('#planRows').onclick = event => {
    if (!event.target.matches('.removeSection')) return
    event.target.closest('.planRow').remove()
    unsaved = true
  }
  $('#addSection').onclick = () => {
    $('#planRows').insertAdjacentHTML('beforeend', planRow({id:0,title:'',fields:[]}))
    $('#planRows .planRow:last-child .planTitle').focus()
    unsaved = true
  }
  $('#planAdd').onclick = () => {
    if (!unsaved || confirm('补充资料会先保存当前目录草稿，继续吗？')) $('#planFiles').click()
  }
  $('#planFiles').onchange = event => run(async () => {
    const files = [...event.target.files]
    event.target.value = ''
    if (!files.length) return
    if (unsaved) job = await request(url, {...read(), confirmed:false})
    $('#planNote').textContent = '正在读取补充资料…'
    try { await upload(files) }
    finally { showPlan(await request(url)) }
  })
  if ($('#suggestPlan')) $('#suggestPlan').onclick = () => run(async () => {
    if (!confirmModel('将发送需求备注、章名、字段名（含同名匹配与可选字段）和结构统计，最多请求一次。建议将更新当前编辑的目录，需人工核对后再保存。')) return
    const button = $('#suggestPlan')
    button.textContent = '正在请求建议…'
    try {
      showPlan(await request(url + '/suggest', {...read(), confirmed:false}))
      unsaved = true
    } finally {
      button.textContent = '按需求建议目录'
    }
  })
}

function showGuide() {
  const render = () => {
    const turns = $('#turns')
    turns.innerHTML = chapter.turns.map(t => {
      const current = t.revision === job.derived.revision
      return `<div class="turn">
        <div class="line"><b>提问</b>
          <small>资料第 ${esc(t.revision)} 版${current ? '' : ' · 已更新，仅供回顾'}</small>
          ${current && t.focus && chapter.state !== 'pending' ? `<button class="plain push" data-focus="${esc(t.focus)}">定位到该项</button>` : ''}
        </div>
        <div class="copy">${esc(t.message)}</div>
        <div class="draftText copy">${esc(t.reply)}</div></div>`
    }).join('')
    turns.scrollTop = turns.scrollHeight
  }
  modal('本章问答', `<h3>${esc(chapter.title)}</h3>
    <p>可问“本章缺什么”，或输入字段、文件名及关键词查找依据。追问“下一处”可继续查找。问答随本章保存，请回到章节核对并纠正取数。</p>
    <div id="turns" class="scroll" aria-live="polite"></div>
    <label>核对内容<textarea id="question" rows="2" maxlength="600" placeholder="输入问题或关键词"></textarea></label>`,
    '发送', async () => {
      const message = $('#question').value.trim()
      if (!message) throw Error('请输入问题或关键词。')
      chapter = await request(part(chapter.id) + '/guide', {seq:chapter.seq, message})
      unsaved = false
      $('#question').value = ''
      render()
    })
  $('#cancel').textContent = '返回章节'
  dialog.oninput = () => { unsaved = Boolean($('#question').value.trim()) }
  $('#turns').onclick = event => {
    const id = event.target.dataset.focus
    if (!id) return
    const index = chapter.blocks.findIndex(b => b.id === id)
    if (index < 0) return
    closeDialog()
    if (dialog.open) return
    filter = 'all'
    page = Math.floor(index / PAGE)
    drawChapter()
    const button = $(`#paper [data-edit="${index}"], #paper [data-map="${index}"]`)
    button?.closest('article').scrollIntoView({block:'center'})
    button?.focus({preventScroll:true})
  }
  render()
}

// Keep proposals separate from edits. Only the preview identifier and chosen targets go back.
async function openAssist(model = false) {
  const url = part(chapter.id) + '/assist'
  const seq = chapter.seq
  const {stamp, rows, notice} = await request(url, {seq, model})
  const kinds = {field:'取数字段', table:'表格', figure:'配图', analysis:'结果分析'}
  const targets = new Map(chapter.blocks.map(b => [b.id, b.location]))
  const selected = new Set()
  const usable = rows.filter(r => r.ready)
  const fields = usable.filter(r => r.kind === 'field')
  const suggest = features.llm && !model && chapter.blocks.some(b => b.canMap && b.mode === 'missing')
  modal('核对填充建议', `<div id="assistPanel">
    <div class="line"><h3>${esc(chapter.title)}</h3>
      ${suggest ? '<button id="assistModel" class="push">模型辅助匹配字段</button>' : ''}
    </div>
    ${notice ? `<p class="warning">${esc(notice)}</p>` : ''}
    ${rows.length ? `<p>只填入勾选项。请核对字段、单位、原图与注释。结果分析还需逐段确认。</p>
      <div class="line">
        <select id="assistKind" aria-label="筛选填充建议">
          <option value="all">全部建议 · ${rows.length}</option>
          ${Object.entries(kinds).map(([key,label]) => {
            const count = rows.filter(r => r.kind === key).length
            return count ? `<option value="${key}">${label} · ${count}</option>` : ''
          }).join('')}
          <option value="blocked">需人工处理 · ${rows.length - usable.length}</option>
        </select>
        <label class="publish"><input id="assistAll" type="checkbox"><span></span></label>
        <div class="line push" id="assistPages">
          <button id="assistPrev" aria-label="上一页建议">‹</button>
          <small></small>
          <button id="assistNext" aria-label="下一页建议">›</button>
        </div>
      </div>
      <div class="scroll" id="assistRows"></div>
      ${fields.length ? `<label class="publish">
        <input type="checkbox" id="assistReuse" disabled>
        <span>将已选取数字段提交为同类课题规则候选。须另行回放、审批后才能发布。盲测请勿勾选。</span>
      </label>` : ''}
      ${usable.length ? `<label>处理说明
        <textarea id="assistReason" maxlength="600" rows="2" placeholder="可选，提交规则候选时请说明依据"></textarea>
      </label>` : ''}` : '<p>本章暂无可列出的填充建议。请核对待处理项，必要时补充资料或手动指定来源。</p>'}
    </div>`, '填入草稿', async () => {
      const reason = $('#assistReason').value.trim()
      const reuse = Boolean($('#assistReuse')?.checked)
      if (reuse && !reason) throw Error('提交取数规则候选需说明依据。')
      const next = await request(url, {seq, stamp, selection:[...selected], reuse, reason})
      page = 0
      filter = 'all'
      await showSavedChapter(next)
      $('#saved').textContent = `已填入 ${selected.size} 项并保存${next.blocks.some(b => b.mode === 'review') ? ' · 分析待核对' : ''}`
    })
  $('#cancel').textContent = '返回章节'
  $('#accept').hidden = !usable.length
  if (suggest) $('#assistModel').onclick = () => run(async () => {
    const reset = unsaved ? '重新查找会清空勾选和处理说明。' : ''
    if (!confirmModel(reset+'将发送目标和候选字段名、匿名编号及工具规则，最多请求一次。不会另发业务数值、正文或文件名。请确认字段名不含敏感信息。')) return
    const button = $('#assistModel')
    button.textContent = '正在请求模型…'
    try { await openAssist(true) }
    finally { button.textContent = '模型辅助匹配字段' }
  })
  if (!rows.length) return
  $('#actions').insertAdjacentHTML('afterbegin','<b id="assistCount" role="status"></b>')
  const list = $('#assistRows')
  const all = $('#assistAll')
  const reuse = $('#assistReuse')
  const reason = $('#assistReason')
  let visible = rows, choices = usable, offset = 0
  function sync() {
    const count = choices.filter(r => selected.has(r.id)).length
    all.checked = count > 0 && count === choices.length
    all.indeterminate = count > 0 && !all.checked
    if (reuse) {
      reuse.disabled = !fields.some(r => selected.has(r.id))
      if (reuse.disabled) reuse.checked = false
      reason.required = reuse.checked
    }
    $('#assistCount').textContent = `已选 ${selected.size} 项`
    $('#accept').disabled = !selected.size || (reuse?.checked && !reason.value.trim())
    unsaved = selected.size > 0 || Boolean(reason?.value.trim())
  }
  function show(start) {
    offset = start
    $('#assistPages').hidden = visible.length <= PAGE
    $('#assistPrev').disabled = !start
    $('#assistNext').disabled = start + PAGE >= visible.length
    $('#assistPages small').textContent = `${1 + start / PAGE} / ${Math.ceil(visible.length / PAGE)}`
    all.disabled = !choices.length
    all.nextElementSibling.textContent = `全选当前类别可用的 ${choices.length} 项${visible.length > PAGE ? '（跨页）' : ''}`
    list.innerHTML = visible.slice(start, start + PAGE).map(r => `
      <div class="assistRow" data-assist-id="${esc(r.id)}" data-assist-kind="${esc(r.kind)}">
        <div class="line">
          ${badge(r.ready ? 'auto' : 'missing', esc(kinds[r.kind]))}
          <b>${esc(r.title)}</b>
          ${r.kind === 'figure' && r.source ? `<button class="plain" data-zoom="${esc(asset(r.source))}">查看原图</button>` : ''}
          ${r.ready ? `<label class="publish push"><input type="checkbox" aria-label="采用 ${esc(r.title)}" data-assist-select="${esc(r.id)}"
            ${selected.has(r.id) ? 'checked' : ''}>采用</label>` : '<small class="push">需人工处理</small>'}
        </div>
        ${targets.has(r.id) && !r.title.includes(targets.get(r.id)) ? `<small>写入位置　${esc(targets.get(r.id))}</small>` : ''}
        <div class="copy">${esc(r.preview)}</div>
        ${r.origin ? `<small class="copy">${esc(r.origin)}</small>` : ''}
      </div>`).join('') || '<p>本章暂无此类建议。</p>'
    list.scrollTop = 0
    sync()
  }
  $('#assistKind').onchange = event => {
    const kind = event.target.value
    visible = rows.filter(r => kind === 'all' || kind === r.kind || (kind === 'blocked' && !r.ready))
    choices = visible.filter(r => r.ready)
    show(0)
  }
  $('#assistPrev').onclick = () => show(offset - PAGE)
  $('#assistNext').onclick = () => show(offset + PAGE)
  all.onchange = () => {
    for (const r of choices) all.checked ? selected.add(r.id) : selected.delete(r.id)
    for (const box of list.querySelectorAll('[data-assist-select]')) box.checked = all.checked
    sync()
  }
  list.onchange = ({target}) => {
    const id = target.dataset.assistSelect
    if (target.checked) selected.add(id)
    else selected.delete(id)
    sync()
  }
  if (reuse) reuse.onchange = sync
  if (reason) reason.oninput = sync
  show(0)
}

function candidateStatus() {
  const bar = $('#candidateBar')
  bar.hidden = job.derived?.state !== 'candidate'
  if (bar.hidden) return
  const sent = Boolean(job.derived.templateId)
  $('#candidateBar span').textContent = sent
    ? '候选已送至模板库。再次修改本报告会使未发布的模板草稿失效。'
    : '候选模板已保存。仅将本次核准稿送入模板库，需补充独立终稿，配对原件回放后人工发布。'
  $('#candidate').textContent = sent ? '打开模板库' : '送入模板库'
  $('#candidate').onclick = () => run(async () => {
    if (!job.derived.templateId) {
      job = await request(path() + '/candidate', {})
      candidateStatus()
    }
    showLearning(await request('/api/templates/' + enc(job.derived.templateId)))
  }, '正在打开候选模板…')
}

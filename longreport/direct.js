'use strict'

// Direct PK reports have no chapter decisions or approval state.
$('#directPK').onclick = () => run(async () => {
  const api = '/api/direct'
  const {templates, root} = await request(api)
  const folder = template => root + '\\templates\\' + template.id
  let selected = templates[0]
  const rows = data => Object.entries(data).map(([key,value]) =>
    `<div class="pkRow"><b>${esc(key)}</b><small>${esc(value)}</small></div>`).join('')
  const options = () => templates.map(item =>
    `<option value="${item.id}" ${selected === item ? 'selected' : ''}>${esc(item.name)}　${esc(item.created.replace('T',' '))}</option>`).join('')
  const fileLink = (uid,action,title) =>
    `<a href="${api}/${uid}/${action}" download="TSP-PK-${action === 'export' ? '报告' : '空模板'}.docx">${title}</a>`

  function page(build, created = false) {
    const submit = build ? addMaster : generate
    modal('TSP · PK 报告', `<div id="pkPanel">
      <div id="pkTabs">
        <button id="pkGenerate" class="${build ? '' : 'primary'}" ${templates.length ? '' : 'disabled'}>直接生成</button>
        <button id="pkBuild" class="${build ? 'primary' : ''}">新建空模板</button>
        <span class="pkState">本机模板库 · ${templates.length} 份</span>
      </div>
      ${build ? `
        <h3>从一份历史报告建立模板</h3>
        <p>提取 PK 章节和表格，清除历史内容。保存后可在本机 Word 中调整模板，映射规则另存为 JSON。</p>
        <label>模板名称<input id="pkName" maxlength="80" value="PK 研究报告"></label>
        <label class="drop">参考报告
          <input type="file" id="pkRef" accept=".docx">
          <span>选择可编辑的 .docx。复杂编号、浮动图和未识别的文字可能被清除。</span>
        </label>` : `
        ${created ? '<p class="pkSuccess">空模板与映射规则已分别保存，可直接使用。</p>' : ''}
        <label>部门模板<select id="pkMaster">${options()}</select></label>
        <div id="pkMeta"></div>
        <label class="drop">本次项目文件夹
          <span>请选择包含 Provantis、方案等子目录的项目根目录，每次只选一个项目。</span>
          <input type="file" webkitdirectory multiple id="pkFolder">
          <span id="pkCount">支持 DOCX、XLSX、PPTX、PDF、PNG、JPEG。单文件上限 128 MB，总计 512 MB。</span>
        </label>
        <small>按目录和文件角色取数。缺项与冲突留空，直接输出可编辑的未审核 Word。${features?.llm && modelTarget === '本机或内网' ? '语义匹配仅向配置的内网模型发送字段标签。' : '使用本机规则，不调用公网模型。'}</small>
        <div id="pkSummary" aria-live="polite"></div>`}
      </div>`,build ? '保存空模板' : '生成并下载 Word',submit)
    $('#cancel').textContent = '关闭'
    $('#pkGenerate').onclick = () => page(false)
    $('#pkBuild').onclick = () => page(true)
    if (build) return
    $('#pkMaster').onchange = () => {
      selected = templates.find(t => t.id === $('#pkMaster').value)
      $('#pkSummary').replaceChildren()
      $('#pkMeta').innerHTML = `<div class="line">
        ${fileLink(selected.id,'template','下载空模板')}
        <button id="pkRuleButton" class="plain">查看映射规则</button>
        <small>建库时识别 ${selected.keys.length} 个不同位置或字段</small>
      </div>
      <small id="pkPath">本机目录　${esc(folder(selected))}</small>
      <div id="pkRules" hidden></div>
      ${warnings(selected.warnings)}`
      $('#pkRuleButton').onclick = () => run(async () => {
        const el = $('#pkRules')
        if (!el.hidden) { el.hidden = true; return }
        const rules = await request(api + '/' + selected.id + '/rules')
        const labels = {copy:'原文',compose:'整理',keep:'固定保留',fixed:'固定写法',blank:'计划留空'}
        el.innerHTML = `<p>在上方目录中编辑 blank.docx 或 mapping.json，保存后下次生成直接读取。</p>` +
          rows(Object.fromEntries(Object.entries(rules.fields).map(([k,s]) =>
            [k,[labels[s.mode],s.source,...(s.aliases||[]),s.text,s.amend && '变更优先'].filter(Boolean).join(' · ')]))) +
          rows(Object.fromEntries(Object.entries(rules.assets).map(([k,s])=>[k,s.roles.join(' → ')])))
        el.hidden = false
      })
    }
    $('#pkMaster').onchange()
    $('#pkFolder').onchange = () => {
      $('#pkSummary').replaceChildren()
      const list = inputs()
      $('#pkCount').textContent = list.length ?
        `${list[0].webkitRelativePath.split('/')[0]} · ${list.length} 份可用格式文件` : '未找到支持的文件。'
    }
  }

  function inputs() {
    return [...$('#pkFolder').files].filter(f => !f.name.startsWith('~$') && f.size &&
      /\.(docx|xlsx|pptx|pdf|png|jpe?g)$/i.test(f.name))
  }

  async function addMaster() {
    const file = $('#pkRef').files[0], name = $('#pkName').value.trim()
    if (!file || !/\.docx$/i.test(file.name) || !name) throw Error('请填写名称并选择一份参考 DOCX。')
    $('#accept').textContent = '正在生成空模板…'
    try {
      selected = await request(api + '?name=' + enc(name),file)
    } finally { $('#accept').textContent = '保存空模板' }
    templates.unshift(selected)
    page(false,true)
  }

  async function generate() {
    const files = inputs()
    if (!files.length) throw Error('请选择包含本次资料的项目文件夹。')
    const list = files.map(f=>({path:f.webkitRelativePath.split('/').slice(1).join('/'),size:f.size}))
    const index = new Blob([JSON.stringify(list)])
    const bundle = new File([index,...files],'project.bin')
    if (files.some(f=>f.size>128*1024**2) || bundle.size>512*1024**2)
      throw Error('单文件不得超过 128 MB，请将本次资料控制在 512 MB 以内。')
    $('#accept').textContent = '正在取数与排版…'
    $('#pkSummary').replaceChildren()
    let job
    try {
      job = await request(api + '/' + selected.id + '/generate?index=' + index.size,bundle)
    } finally { $('#accept').textContent = '生成并下载 Word' }
    const missing = {...job.issues,...job.unreadable}
    const count = Object.keys(missing).length
    $('#pkSummary').innerHTML = `<div class="line"><strong class="pkSuccess">报告已生成</strong>
      ${fileLink(job.id,'export','下载 Word')}</div>
      <small>匹配 ${job.matched} / ${job.total} 份资料，${Object.keys(job.sources).length} 处有来源记录。计划留空不计缺项。</small>
      ${count ? `<details class="warning"><summary>${count} 条取数说明，已继续生成</summary>${rows(missing)}</details>` : ''}
      <details><summary>取数出处和保存位置</summary>${rows(job.sources)}
        <small>${esc(root)}\\reports\\${job.id}\\trace.json</small></details>`
    $('#pkSummary a').click()
    $('#pkSummary').scrollIntoView({block:'nearest'})
  }
  page(!templates.length)
},'正在读取 TSP 模板库…')

"""Offline documents from a saved report. No model calls or external assets."""
import asyncio
from datetime import datetime
from html import escape
from io import BytesIO
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

MODES = {'own': '自己的直播复盘', 'benchmark': '对标直播拆解', 'distill': '话术总结提炼', 'ecommerce': '主播能力复盘'}


def display_time(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone().strftime('%Y-%m-%d %H:%M:%S %z') if stamp.tzinfo else str(value)
    except (TypeError, ValueError):
        return str(value or '')


def blocks(state, record):
    r = state.get('result')
    if not r:
        raise ValueError('还没有已完成的大模型报告，请先生成报告')
    out = []
    evidence_times = {str(ev.get('speech_id')): display_time(ev.get('captured_at')) for ev in r.get('evidence', [])}
    def reference_times(ids):
        return '相关原话时间：' + '、'.join(evidence_times.get(str(i), '引用待核对') for i in ids)

    def add(kind, text):
        if text is not None and str(text).strip():
            # XML 1.0 disallows control characters, including those in model output.
            text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]', '', str(text))
            if kind != 'quote':
                text = re.sub(r'(?:原话\s*)?#(\d+)', lambda m: '（原话时间：'+evidence_times.get(m[1], '待核对')+'）', text)
            out.append((kind, text))
    def markdown(text):
        for line in str(text or '').splitlines():
            match = re.match(r'^#{1,6}\s+(.+)', line)
            if line.strip().startswith('```'):
                continue
            add('h3' if match else 'p', match[1] if match else line)
    add('h1', MODES.get(r.get('mode'), '直播分析报告'))
    add('meta', record.get('name', '直播记录'))
    add('meta', f"采集范围：{display_time(record.get('first_seen'))} 至 {display_time(record.get('last_seen'))}")
    add('meta', f"报告生成：{display_time(r.get('created_at'))}  |  模型：{r.get('model', '')}")
    add('note', '本文件来自已保存报告；导出不会调用模型。时间从采集起点计算，不代表实际开播。')
    if state.get('stale'):
        add('note', '旧报告提示：资料或分析方法已有变化。本文件保留上次完成结果，未重新生成。')
    if (state.get('job') or {}).get('status') in ('running', 'failed', 'cancelled'):
        add('note', '当前任务未完成；以下为上次成功保存的报告。')
    if r.get('mode') == 'distill':
        add('h2', '当前直播总结')
        add('p', r.get('summary'))
        for product in r.get('products', []):
            add('h2', product.get('name', '待确认款式'))
            add('p', product.get('variant'))
            add('h3', '面料与版型')
            add('p', product.get('material_fit'))
            add('h3', '设计细节与穿着效果')
            add('p', product.get('design_effect'))
            add('h3', '价格、尺码、库存与成交')
            add('p', product.get('price_size_inventory'))
            if product.get('evidence_ids'): add('meta', reference_times(product['evidence_ids']))
            for outfit in product.get('outfits', []):
                add('h3', '搭配：'+str(outfit.get('name') or '待确认'))
                add('p', outfit.get('speech'))
                if outfit.get('evidence_ids'): add('meta', reference_times(outfit['evidence_ids']))
        if r.get('review_items'):
            add('h2', '待复核信息')
            for item in r['review_items']: add('p', item)
        if r.get('uncertain_items'):
            add('h2', '不确定词语')
            for item in r['uncertain_items']: add('p', item)
        add('h2', '完整原话整合版')
        markdown(r.get('report'))
        add('h2', '原话证据')
        for ev in r.get('evidence', []):
            add('meta', display_time(ev.get('captured_at')))
            add('quote', ev.get('quote'))
        return out
    if r.get('mode') == 'ecommerce':
        sources={(item.get('type'),str(item.get('id'))):item for item in r.get('evidence_details',[])}
        def add_refs(items):
            for ref in items or []:
                source=sources.get((ref.get('type'),str(ref.get('id'))),{})
                if not source:continue
                add('meta', f"证据 · {display_time(source.get('captured_at') or source.get('listed_at'))}")
                add('quote', source.get('quote') or f"{source.get('name','')}{' · '+source['price'] if source.get('price') else ''}")
        coverage=r.get('coverage') or {}
        add('h2','本场覆盖')
        add('p',f"转写 {coverage.get('transcript_count',0)} 段；弹幕 {coverage.get('chat_count',0)} 条；商品 {coverage.get('product_count',0)} 件。弹幕分类{'已完成' if coverage.get('chat_analysis_available') else '未完成'}。")
        for index,item in enumerate(r.get('summary',[]),1):
            add('h2',f"本场结论 {index}");add('p',item.get('claim'));add('meta','证据强度：'+str(item.get('confidence','')));add_refs(item.get('evidence'))
        add('h2','能力观察')
        for item in r.get('dimensions',[]):
            add('h3',str(item.get('label',''))+' · '+str(item.get('status','')))
            add('p','观察：'+str(item.get('observation','')));add('p','解释：'+str(item.get('interpretation','')));add('p','建议：'+str(item.get('suggestion','')));add_refs(item.get('evidence'))
        add('h2','商品讲解')
        for item in r.get('products',[]):
            add('h3',item.get('name') or item.get('product_id'));add('p','匹配依据：'+str(item.get('match_basis',''))+'；置信度：'+str(item.get('confidence','')));add('p',item.get('observations'));add_refs(item.get('evidence'))
        add('h2','弹幕互动')
        for item in r.get('interactions',[]):
            add('h3',item.get('category'));add('p',item.get('summary'));add_refs(item.get('evidence'))
        for item in r.get('experiments',[]):
            add('h2','下一场主实验');add('p','触发：'+str(item.get('trigger','')));add('p','执行：'+str(item.get('action','')));add('p','观察：'+str(item.get('measure','')));add('p','复查规则：'+str(item.get('decision_rule','')));add_refs(item.get('evidence'))
        add('h2','资料局限')
        for item in r.get('limitations',[]):add('p',item)
        return out
    structured = r.get('sop_version') == '1.0' and isinstance(r.get('conclusion'), dict)
    if structured:
        conclusion = r.get('conclusion') or {}
        add('h2', '一、直播总结' if r.get('mode') == 'own' else '一、对标直播总结')
        add('p', r.get('summary'))
        add('h3', '下一场先做')
        add('p', conclusion.get('priority_change'))
        add('h3', '值得保留' if r.get('mode') == 'own' else '值得学习')
        for item in conclusion.get('keep', []):
            add('p', item.get('text'))
            if item.get('evidence_ids'): add('meta', reference_times(item['evidence_ids']))
        add('p', '判断依据：'+str(conclusion.get('rationale') or ''))
        add('p', '判断目前不能确定：'+str(conclusion.get('effect_boundary') or ''))
        add('h2', '二、本场直播框架' if r.get('mode') == 'own' else '二、对标直播框架')
        add('p', r.get('structure_type'))
        add('p', r.get('cycle_reasoning'))
        for item in r.get('process_map', []):
            add('h3', f"{item.get('start_seconds', 0)} - {item.get('end_seconds', 0)} 秒 | {item.get('viewer_task', '')} | {item.get('verdict', '')}")
            add('p', '实际动作：'+str(item.get('host_action') or ''))
            add('p', '观众反应与后续安排：'+str(item.get('audience_state') or '')+'；'+str(item.get('handoff_state') or ''))
            add('p', item.get('reason'))
            if item.get('evidence_ids'): add('meta', reference_times(item['evidence_ids']))
        add('h2', '三、重点改进' if r.get('mode') == 'own' else '三、核心借鉴点')
        for item in r.get('diagnoses', []):
            add('h3', item.get('title'))
            add('p', '实际情况：'+str(item.get('observation') or ''))
            add('p', '为什么值得注意：'+str(item.get('mechanism') or ''))
            add('p', '还可能是什么原因：'+str(item.get('alternatives') or ''))
            add('p', '目前不能确定：'+str(item.get('boundary') or ''))
            if item.get('evidence_ids'): add('meta', reference_times(item['evidence_ids']))
        add('h2', '四、下场优化方案' if r.get('mode') == 'own' else '四、借鉴与试播方案')
        for i, item in enumerate(r.get('experiments', []), 1):
            add('h3', f"{i}. {item.get('change', '')}")
            add('meta', '建议话术（不是直播原话）')
            markdown(item.get('script'))
            add('p', '位置/角色：'+str(item.get('location') or '')+'；'+str(item.get('owner_role') or ''))
            if item.get('evidence_ids'): add('meta', reference_times(item['evidence_ids']))
        verification = r.get('verification') or {}
        add('h2', '五、执行与效果复核' if r.get('mode') == 'own' else '五、试播效果验证')
        for item in r.get('experiments', []):
            add('h3', item.get('change'))
            add('p', '重点看：'+str(item.get('primary_metric') or '')+'；同时别忽略：'+str(item.get('guardrail_metric') or ''))
            add('p', '比较：'+str(item.get('comparator') or '')+'；复查：'+str(item.get('observation_window') or ''))
            add('p', '怎样决定继续还是调整：'+str(item.get('decision_rule') or ''))
            add('p', '目前的情况：'+str(item.get('baseline') or '未知'))

        add('p', '执行状态：'+str(verification.get('execution_status') or ''))
        add('p', '结果：'+str(verification.get('outcome') or '')+'；复查状态：'+str(verification.get('status') or ''))
        for check in verification.get('checks', []):
            add('p', f"{check.get('item', '')}：{check.get('status', '')}；{check.get('result', '')}；下一步：{check.get('next_decision', '')}")
        add('h2', '附录：补充说明')
        markdown(r.get('report'))
    else:
        add('h2', '一、核心判断')
        markdown(r.get('summary'))
        for note in r.get('review_notes', []):
            add('p', note)
        add('h2', '二、整场材料地图')
        add('p', r.get('structure_type'))
        markdown(r.get('cycle_reasoning'))
        for p in r.get('phases', []):
            add('h3', f"{p.get('start_seconds', 0)} - {p.get('end_seconds', 0)} 秒 | {p.get('purpose', '')}")
            markdown(p.get('summary'))
            if p.get('evidence_ids'):
                add('meta', reference_times(p['evidence_ids']))
        add('h2', '三、关键片段与对照')
        markdown(r.get('report'))
        add('h2', '四、具体改法与验证')
        for i, action in enumerate(r.get('actions', []), 1):
            add('h3', f"{i}. {action.get('change', '')}")
            add('meta', '建议话术（不是直播原话）')
            markdown(action.get('script'))
            add('meta', '验证方法（待执行确认）')
            markdown(action.get('verification'))
            if action.get('evidence_ids'):
                add('meta', reference_times(action['evidence_ids']))
    add('h2', '附录：相关原话')
    for ev in r.get('evidence', []):
        add('h3', display_time(ev.get('captured_at')))
        add('quote', ev.get('quote'))
    add('h2', '附录：资料范围与说明')
    for item in r.get('limitations', []):
        add('p', item)
    add('p', '业务背景：'+str(r.get('context') or '未提供'))
    if r.get('skill_digest'):
        add('meta', '分析方法：获客直播复盘')
    for i, cycle in enumerate(r.get('cycles', []), 1):
        add('h3', f"循环 {i}：{cycle.get('start_seconds', 0)} - {cycle.get('end_seconds', 0)} 秒（{'完整轮' if cycle.get('complete') else '残轮'}）")
        markdown(cycle.get('summary'))
        add('meta', reference_times(cycle.get('evidence_ids', [])))
        for stage in cycle.get('stages', []):
            add('p', f"{stage.get('start_seconds', 0)} - {stage.get('end_seconds', 0)} 秒 | {stage.get('purpose', '')}：{stage.get('summary', '')}")
            add('meta', reference_times(stage.get('evidence_ids', [])))
    coverage = r.get('coverage') or {}
    if coverage:
        add('h3', '报告生成时的资料范围')
        if coverage.get('legacy'):
            add('p', '本次为历史片段汇总，未确认属于同一完整直播场次。')
        labels = {'transcript_count':'已完成转写片段', 'pending_chunks':'待转写片段', 'failed_chunks':'失败片段',
                  'duration_seconds':'采集跨度（秒）', 'spoken_seconds':'已转写音频（秒）'}
        for key, label in labels.items():
            if key in coverage: add('p', f'{label}：{coverage[key]}')
        if 'online_samples' in coverage:
            add('p', f"在线人数实际采样：{len(coverage['online_samples'])} 个；采样不等于全量观看或成交数据。")
        for gap in coverage.get('gaps', []):
            add('p', f"采集缺口：{display_time(gap.get('started_at'))} 至 {display_time(gap.get('ended_at')) or '未确认恢复'}；{gap.get('reason', '')}")
    if r.get('reading_coverage'):
        add('h3', '通读覆盖')
        for i, group in enumerate(r['reading_coverage'], 1):
            add('p', f"第 {i} 组 · {group.get('range', [])} 秒 · 原话编号："+', '.join(map(str, group.get('speech_ids', []))))
    return out


def html_document(content):
    parts = []
    for kind, text in content:
        tag = kind if kind in ('h1', 'h2', 'h3') else ('pre' if kind == 'code' else 'p')
        parts.append(f'<{tag} class="{kind}">{escape(text)}</{tag}>')
    return '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><style>
@page { size:A4; margin:20mm 19mm 22mm; }
* { box-sizing:border-box; } body { color:#172a24; font:11pt/1.75 "Microsoft YaHei","PingFang SC","Noto Sans CJK SC",sans-serif; }
h1 { font-size:26pt; line-height:1.4; margin:0 0 12pt; } h2 { font-size:16pt; margin:23pt 0 10pt; border-bottom:1px solid #bacfc4; padding-bottom:6pt; }
h3 { font-size:12pt; margin:14pt 0 5pt; } h1,h2,h3 { break-after:avoid; }
p { margin:5pt 0 9pt; white-space:pre-wrap; overflow-wrap:anywhere; orphans:3; widows:3; }
.meta { color:#53665b; font-size:9pt; } .note { background:#eef4ef; padding:9pt 12pt; font-size:10pt; }
.quote { border-left:3px solid #448166; padding-left:12pt; } pre { white-space:pre-wrap; overflow-wrap:anywhere; font:9pt/1.65 "Microsoft YaHei","PingFang SC",sans-serif; color:#53665b; }
</style><body>'''+''.join(parts)+'</body></html>'


async def pdf_bytes(content):
    from collector import DouyinCollector
    from playwright.async_api import async_playwright
    # A disposable browser; never shares the capture/login profile.
    try:
        async with asyncio.timeout(50):
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(**getattr(DouyinCollector, '_chrome_launch_options', lambda: {'channel':'chrome'})(), headless=True, timeout=15000)
                try:
                    context = await browser.new_context(java_script_enabled=False, offline=True)
                    await context.route('**/*', lambda route: route.abort())
                    page = await context.new_page()
                    await page.set_content(html_document(content), wait_until='load', timeout=10000)
                    return await page.pdf(format='A4', print_background=True, prefer_css_page_size=True,
                        display_header_footer=True, header_template='<span></span>',
                        footer_template='<div style="font-size:9px;width:100%;text-align:center;color:#627568">直播分析报告 · <span class="pageNumber"></span> / <span class="totalPages"></span></div>')
                finally:
                    await browser.close()
    except Exception as exc:
        raise ValueError('PDF 导出失败，请检查本机 Chrome 安装；可先导出 Word。') from exc


def docx_bytes(content):
    # Minimal standards-compliant OOXML package; no Office/runtime dependency.
    ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    rel_ns = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    package_rel_ns = 'http://schemas.openxmlformats.org/package/2006/relationships'
    wp_ns = 'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing'
    drawing_ns = 'http://schemas.openxmlformats.org/drawingml/2006/main'
    picture_ns = 'http://schemas.openxmlformats.org/drawingml/2006/picture'
    ET.register_namespace('w', ns)
    ET.register_namespace('r', rel_ns)
    ET.register_namespace('wp', wp_ns)
    ET.register_namespace('a', drawing_ns)
    ET.register_namespace('pic', picture_ns)
    def element(parent, name, attrs=None):
        return ET.SubElement(parent, '{'+ns+'}'+name, {'{'+ns+'}'+k: str(v) for k,v in (attrs or {}).items()})
    def foreign(parent, namespace, name, attrs=None):
        return ET.SubElement(parent, '{'+namespace+'}'+name, attrs or {})
    document = ET.Element('{'+ns+'}document')
    body = element(document, 'body')
    style_map = {'h1':'Title', 'h2':'Heading1', 'h3':'Heading2', 'meta':'Meta', 'note':'Quote', 'quote':'Quote', 'code':'Code'}
    image_files = []
    for kind, text in content:
        p = element(body, 'p')
        props = element(p, 'pPr')
        element(props, 'pStyle', {'val':style_map.get(kind, 'Normal')})
        if kind == 'image' and isinstance(text, dict) and text.get('data'):
            index = len(image_files) + 1
            relation_id = f'rId{index + 1}'
            filename = f'image{index}.jpg'
            image_files.append((filename, text['data'], relation_id))
            description = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]', '', str(text.get('description') or '商品图片'))
            run = element(p, 'r')
            drawing = element(run, 'drawing')
            inline = foreign(drawing, wp_ns, 'inline', {'distT':'0', 'distB':'0', 'distL':'0', 'distR':'0'})
            width, height = max(1, int(text.get('width') or 1)), max(1, int(text.get('height') or 1))
            extent = 1325880 / max(width, height)
            cx, cy = max(1, int(width * extent)), max(1, int(height * extent))
            foreign(inline, wp_ns, 'extent', {'cx':str(cx), 'cy':str(cy)})
            foreign(inline, wp_ns, 'effectExtent', {'l':'0', 't':'0', 'r':'0', 'b':'0'})
            foreign(inline, wp_ns, 'docPr', {'id':str(index), 'name':filename, 'descr':description})
            frame = foreign(inline, wp_ns, 'cNvGraphicFramePr')
            foreign(frame, drawing_ns, 'graphicFrameLocks', {'noChangeAspect':'1'})
            graphic = foreign(inline, drawing_ns, 'graphic')
            graphic_data = foreign(graphic, drawing_ns, 'graphicData', {'uri':picture_ns})
            picture = foreign(graphic_data, picture_ns, 'pic')
            nonvisual = foreign(picture, picture_ns, 'nvPicPr')
            foreign(nonvisual, picture_ns, 'cNvPr', {'id':str(index), 'name':filename, 'descr':description})
            foreign(nonvisual, picture_ns, 'cNvPicPr')
            fill = foreign(picture, picture_ns, 'blipFill')
            foreign(fill, drawing_ns, 'blip', {'{'+rel_ns+'}embed':relation_id})
            stretch = foreign(fill, drawing_ns, 'stretch')
            foreign(stretch, drawing_ns, 'fillRect')
            shape = foreign(picture, picture_ns, 'spPr')
            transform = foreign(shape, drawing_ns, 'xfrm')
            foreign(transform, drawing_ns, 'off', {'x':'0', 'y':'0'})
            foreign(transform, drawing_ns, 'ext', {'cx':str(cx), 'cy':str(cy)})
            geometry = foreign(shape, drawing_ns, 'prstGeom', {'prst':'rect'})
            foreign(geometry, drawing_ns, 'avLst')
            continue
        for i, line in enumerate(text.split('\n')):
            run = element(p, 'r')
            if i:
                element(run, 'br')
            t = element(run, 't'); t.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve'); t.text = line
    section = element(body, 'sectPr')
    element(section, 'pgSz', {'w':11906, 'h':16838})
    element(section, 'pgMar', {'top':1134, 'right':1077, 'bottom':1247, 'left':1077, 'header':500, 'footer':500, 'gutter':0})
    styles = ET.Element('{'+ns+'}styles')
    for name, size, color, bold in [('Normal',22,'172A24',False), ('Title',48,'172A24',True), ('Heading1',32,'226648',True), ('Heading2',25,'172A24',True), ('Meta',19,'53665B',False), ('Quote',22,'365448',False), ('Code',18,'53665B',False)]:
        s = element(styles, 'style', {'type':'paragraph', 'styleId':name})
        element(s, 'name', {'val':name})
        if name != 'Normal':
            element(s, 'basedOn', {'val':'Normal'})
        pp = element(s, 'pPr'); element(pp, 'spacing', {'before':240 if bold else 60, 'after':130, 'line':360, 'lineRule':'auto'})
        if bold:
            element(pp, 'keepNext')
            element(pp, 'outlineLvl', {'val':0 if name == 'Heading1' else 1 if name == 'Heading2' else 9})
        rp = element(s, 'rPr'); element(rp, 'rFonts', {'ascii':'Calibri', 'hAnsi':'Calibri', 'eastAsia':'Microsoft YaHei'})
        element(rp, 'sz', {'val':size}); element(rp, 'color', {'val':color}); element(rp, 'lang', {'val':'zh-CN', 'eastAsia':'zh-CN'})
        if bold: element(rp, 'b')
    content_types = '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>'
    if image_files:
        content_types = content_types.replace('</Types>', '<Default Extension="jpg" ContentType="image/jpeg"/></Types>')
    relationships = ET.Element('{'+package_rel_ns+'}Relationships')
    foreign(relationships, package_rel_ns, 'Relationship', {'Id':'rId1', 'Type':rel_ns+'/styles', 'Target':'styles.xml'})
    for filename, _, relation_id in image_files:
        foreign(relationships, package_rel_ns, 'Relationship', {'Id':relation_id, 'Type':rel_ns+'/image', 'Target':'media/'+filename})
    files = {
        '[Content_Types].xml': content_types,
        '_rels/.rels': '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        'word/_rels/document.xml.rels': ET.tostring(relationships, encoding='utf-8', xml_declaration=True),
        'word/document.xml': ET.tostring(document, encoding='utf-8', xml_declaration=True),
        'word/styles.xml': ET.tostring(styles, encoding='utf-8', xml_declaration=True),
    }
    output = BytesIO()
    with ZipFile(output, 'w', ZIP_DEFLATED) as z:
        for name, data in files.items(): z.writestr(name, data)
        for filename, payload, _ in image_files: z.writestr('word/media/'+filename, payload)
    return output.getvalue()

"""用标准库打包 Word 文档，离线部署无需安装 Office 或第三方运行库。"""
from io import BytesIO
import re
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZIP_DEFLATED

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def paragraph(text, style="Normal", link=None):
    run = f'<w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r>'
    if link:
        run = f'<w:hyperlink w:anchor="chapter{link}">{run}</w:hyperlink>'
    return f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>{run}</w:p>'


def styles():
    parts = []
    for name, size in (("Normal", 24), ("Title", 38), ("Heading1", 30), ("Heading2", 26)):
        level = int(name[-1]) - 1 if name.startswith("Heading") else None
        heading = '<w:keepNext/>' if name != "Normal" else ""
        outline = f'<w:outlineLvl w:val="{level}"/>' if level is not None else ""
        bold = "<w:b/>" if name != "Normal" else ""
        before = 240 if heading else 0
        parts.append(f'''<w:style w:type="paragraph" w:styleId="{name}">
          <w:name w:val="{name}"/><w:pPr>{heading}<w:spacing w:before="{before}" w:after="120"
          w:line="264" w:lineRule="auto"/>{outline}</w:pPr><w:rPr>
          <w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="宋体"/>
          {bold}<w:sz w:val="{size}"/></w:rPr></w:style>''')
    return f'<w:styles xmlns:w="{W}">{"".join(parts)}</w:styles>'


def word_document(text, version):
    if not isinstance(text, str) or not text.strip() or len(text) > 100_000:
        raise ValueError("规格正文不能为空或超过 100000 字")
    version = str(version or "草稿")[:100]
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", text + version):
        raise ValueError("正文含 Word 不支持的控制字符")
    lines = [s for s in text.splitlines() if not s.startswith("<!-- req-high-water:")]
    title = lines.pop(0)[2:] if lines and lines[0].startswith("# ") else "需求规格说明书"
    page = '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
    body = [paragraph(title, "Title"), paragraph(version), page, paragraph("目录", "Title")]
    chapters = [s[3:] for s in lines if s.startswith("## ")]
    body.extend(paragraph(name, link=i) for i, name in enumerate(chapters, 1))
    if not chapters:
        body.append(paragraph("规格正文"))
    body.append(page)
    i = 0
    for line in lines:
        if line.startswith("## "):
            i += 1
            body.extend([f'<w:bookmarkStart w:id="{i}" w:name="chapter{i}"/>',
                         paragraph(line[3:], "Heading1"), f'<w:bookmarkEnd w:id="{i}"/>'])
        elif line.startswith("### "):
            body.append(paragraph(line[4:], "Heading2"))
        elif line.strip():
            body.append(paragraph(line))
    return package_document(body)


def package_document(body):
    document = f'''<w:document xmlns:w="{W}" xmlns:r="{R}"><w:body>{"".join(body)}
      <w:sectPr><w:footerReference w:type="default" r:id="f"/>
      <w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440" w:bottom="1440"
      w:left="1440" w:right="1440" w:header="720" w:footer="720" w:gutter="0"/>
      </w:sectPr></w:body></w:document>'''
    footer = f'''<w:ftr xmlns:w="{W}"><w:p><w:pPr><w:jc w:val="center"/></w:pPr>
      <w:fldSimple w:instr="PAGE"><w:r><w:t>1</w:t></w:r></w:fldSimple></w:p></w:ftr>'''
    types = "".join(f'<Override PartName="/word/{part}.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}+xml"/>'
                    for part, kind in (("document", "document.main"), ("footer1", "footer"), ("styles", "styles")))
    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", f'''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
            <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
            {types}</Types>''')
        z.writestr("_rels/.rels", f'<Relationships xmlns="{REL}"><Relationship Id="d" Type="{R}/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr("word/_rels/document.xml.rels", f'''<Relationships xmlns="{REL}">
            <Relationship Id="f" Type="{R}/footer" Target="footer1.xml"/>
            <Relationship Id="s" Type="{R}/styles" Target="styles.xml"/></Relationships>''')
        z.writestr("word/styles.xml", styles())
        z.writestr("word/document.xml", document)
        z.writestr("word/footer1.xml", footer)
    return buf.getvalue()

"""Markdown simples -> HTML seguro (titulos, listas, negrito, tabelas)."""
import html
import re


def md_html(texto):
    """Markdown simples -> HTML seguro (titulos, listas, negrito, italico, tabelas, codigo)."""
    def inline(s):
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<!\*)\*(?!\s)(.+?)\*", r"<em>\1</em>", s)
        s = re.sub(r"`(.+?)`", r"<code>\1</code>", s)
        return s
    out, lista, tabela = [], None, []

    def fechar():
        nonlocal lista, tabela
        if lista:
            out.append(f"</{lista}>")
            lista = None
        if tabela:
            linhas = [l for l in tabela if not re.match(r"^\|?\s*:?-{2,}", l.replace(" ", ""))]
            out.append("<table class='md'>")
            for k, l in enumerate(linhas):
                tag = "th" if k == 0 else "td"
                cels = [c.strip() for c in l.strip().strip("|").split("|")]
                out.append("<tr>" + "".join(f"<{tag}>{inline(c)}</{tag}>" for c in cels) + "</tr>")
            out.append("</table>")
            tabela = []

    for l in texto.splitlines():
        s = l.rstrip()
        if s.lstrip().startswith("|"):
            if lista:
                out.append(f"</{lista}>")
                lista = None
            tabela.append(s)
            continue
        if tabela:
            fechar()
        m = re.match(r"^(#{1,4})\s+(.*)", s)
        if m:
            fechar()
            n = min(len(m.group(1)) + 2, 6)
            out.append(f"<h{n}>{inline(m.group(2))}</h{n}>")
            continue
        m = re.match(r"^\s*([-*]|\d+\.)\s+(.*)", s)
        if m:
            tipo = "ol" if m.group(1)[0].isdigit() else "ul"
            if lista != tipo:
                fechar()
                out.append(f"<{tipo}>")
                lista = tipo
            out.append(f"<li>{inline(m.group(2))}</li>")
            continue
        fechar()
        if s.strip():
            out.append(f"<p>{inline(s)}</p>")
    fechar()
    return "\n".join(out)

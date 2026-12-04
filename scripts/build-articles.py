#!/usr/bin/env python3
"""
把 posts/*.html 正文片段编译成 SEO/GEO 友好的独立静态页 /insights/<slug>.html

做四件事：
1. 抽出正文（去掉重复的标题/<hr>前的元信息）
2. 把 base64 内联图片落成实体文件，并压缩成 webp（LCP 与图片收录）
3. 生成带完整 head / Open Graph / Article + BreadcrumbList 结构化数据的页面
4. 重新生成 sitemap.xml

用法：python3 scripts/build-articles.py
"""

import base64
import datetime
import json
import re
import sys
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    sys.exit("需要 Pillow：/Users/cen/.workbuddy/binaries/python/envs/default/bin/pip install Pillow")

ROOT = Path(__file__).resolve().parent.parent
SITE = "https://www.bj-ip.com"
BRAND = "怡亚科技"
MAX_W = 1600
QUALITY = 82

# 文章 id -> 语义化 slug（新增文章时在这里补一行，或留空自动生成）
SLUG_MAP = {
    "ip01": "ip-creation-framework",
    # GEO 是独立栏目，所以 slug 不再带 geo- 前缀（否则出现 /geo/geo-xxx）
    "geo01": "website-audit",
    "geo02": "kpi-metrics",
    "geo03": "limits",
    "geo04": "keyword-content-distribution",
    "geo05": "first-90-days",
    "article-miqvvmld-1osi": "overseas-brand-global-media",
    "article-mhqo73q0-csd8": "digital-marketing-transformation",
    "article-mhq9eitm-3wrg": "overseas-ecommerce-brand-strategy",
    "article-mhq9lhd6-1xna": "medical-aesthetics-marketing",
}

# 不进入 sitemap / 列表页的文章（内容未确认发布时放这里）
UNPUBLISHED = set()

# 两个栏目各自独立：GEO 是产品线内容，入口在 /geo/；其余是品牌 blog
SECTION_GEO, SECTION_INSIGHTS = "geo", "insights"
SECTION_META = {
    SECTION_INSIGHTS: {
        "name": "全域智能洞察", "href": "/insights.html",
        "back": "返回全部洞察",
    },
    SECTION_GEO: {
        "name": "GEO", "href": "/geo/",
        "back": "返回 GEO 栏目",
    },
}


def section_of(a: dict) -> str:
    """带 GEO 标签的文章归入独立栏目，其余留在洞察 blog。"""
    return SECTION_GEO if "GEO" in a.get("tags", []) else SECTION_INSIGHTS


def slugify(article_id: str) -> str:
    if article_id in SLUG_MAP:
        return SLUG_MAP[article_id]
    s = re.sub(r"[^a-z0-9]+", "-", article_id.lower()).strip("-")
    return s or "article"


def optimize_image(src: Path) -> Path:
    """超过 200KB 或超宽的图片转 webp，返回最终使用的路径。"""
    if src.suffix.lower() == ".webp":
        return src
    dst = src.with_suffix(".webp")
    try:
        if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
            return dst
        im = Image.open(src)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        if im.width > MAX_W:
            im = im.resize((MAX_W, round(im.height * MAX_W / im.width)), Image.LANCZOS)
        im.save(dst, "WEBP", quality=QUALITY, method=6)
        return dst
    except Exception as e:
        print(f"    ! 图片转换失败 {src.name}: {e}")
        return src


def materialize_base64(html: str, article_id: str) -> str:
    """把 data:image/... 内联图落成文件。"""
    counter = {"n": 0}

    def repl(m):
        mime, payload = m.group(2), m.group(3)
        counter["n"] += 1
        ext = ".png" if "png" in mime else (".jpg" if "jpe" in mime else ".png")
        out = ROOT / "img" / "posts" / f"{article_id}-inline-{counter['n']}{ext}"
        out.parent.mkdir(parents=True, exist_ok=True)
        if not out.exists():
            out.write_bytes(base64.b64decode(payload))
        return 'src="/img/posts/' + out.name + '"'

    return re.sub(r'src="(data:image/([a-z+]+);base64,([^"]+))"', repl, html)


def fix_image_paths(html: str) -> str:
    """相对 img/posts/x.png 改成站内绝对路径，避免 /insights/ 下 404。"""
    return re.sub(r'src="img/', 'src="/img/', html)


def add_image_attrs(html: str, title: str) -> str:
    """补 alt / loading / width / height（CLS 与图片 SEO）。"""
    n = {"i": 0}

    def repl(m):
        tag = m.group(0)
        src = re.search(r'src="([^"]+)"', tag)
        if not src:
            return tag
        n["i"] += 1
        extra = ""
        # alt 已有就保留原值，没有才补
        if " alt=" not in tag:
            extra += f' alt="{title} - 图{n["i"]}"'
        if "loading=" not in tag:
            extra += ' loading="lazy"'
        if "decoding=" not in tag:
            extra += ' decoding="async"'
        # 尺寸独立判断，不看 alt（原逻辑因此在已有 alt 时漏掉 width/height）
        if "width=" not in tag or "height=" not in tag:
            local = ROOT / src.group(1).lstrip("/")
            try:
                with Image.open(local) as im:
                    extra += f' width="{im.width}" height="{im.height}"'
            except Exception:
                pass
        return tag.replace("<img", f"<img{extra}", 1)

    return re.sub(r"<img[^>]*>", repl, html)


def extract_content(raw: str, title: str) -> str:
    body = raw
    if "<hr" in body:
        body = body.split("<hr", 1)[1]
        body = body[body.find(">") + 1:] if ">" in body else body
    body = body.strip()

    # 正文里与页面标题重复的那个 h1 直接删掉（页面顶部已有 h1）
    for m in re.finditer(r"<h1[^>]*>(.*?)</h1>", body, re.S):
        if re.sub(r"<[^>]+>", "", m.group(1)).strip() == title.strip():
            body = body[:m.start()] + body[m.end():]
            break

    # 其余标题层级统一降一级，保证一页只有一个 h1
    body = re.sub(r"<h1([^>]*)>", r"<h2\1>", body)
    body = re.sub(r"</h1>", "</h2>", body)

    # 给正文 h2 加锚点，供「本文要点」跳转（也方便 AI 按小节切分引用）
    counter = {"n": 0}

    def add_id(m):
        open_tag, inner = m.group(1), m.group(2)
        counter["n"] += 1
        if "id=" in open_tag:
            return m.group(0)
        new_tag = open_tag[:-1] + f' id="sec-{counter["n"]}">'
        return f"{new_tag}{inner}</h2>"

    body = re.sub(r"(<h2[^>]*>)(.*?)</h2>", add_id, body, flags=re.S)
    return body


def key_points(content: str):
    """从正文 h2 生成「本文要点」——可见、可跳转、可被 AI 按节抽取。"""
    items = re.findall(r'<h2[^>]*id="([^"]+)"[^>]*>(.*?)</h2>', content, re.S)
    out = []
    for anchor, text in items:
        clean = re.sub(r"<[^>]+>", "", text).strip()
        if clean:
            out.append((anchor, clean))
    return out


def plain_text(html: str) -> str:
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"&[a-z]+;", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;"))


def load_partial(name: str, prefix: str = "/") -> str:
    p = ROOT / name
    if not p.exists():
        return ""
    html = p.read_text(encoding="utf-8")
    m = re.search(r"<header>.*?</header>", html, re.S)
    if not m:
        m = re.search(r"<footer>.*?</footer>", html, re.S)
    if not m:
        return ""
    out = m.group(0)
    if prefix == "/":
        out = re.sub(r'(href|src)="(?!https?:|//|/|#|mailto:|tel:)([^"]+)"', r'\1="/\2"', out)
    return out



def faq_ld(content: str):
    """把正文里的 .geo-faq 折叠块提取成 FAQPage 结构化数据。"""
    pairs = re.findall(
        r"<details[^>]*>\s*<summary[^>]*>(.*?)</summary>\s*<div class=\"faq-a\">(.*?)</div>",
        content, re.S)
    if len(pairs) < 3:
        return None
    clean = lambda x: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", x)).strip()
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": clean(q),
             "acceptedAnswer": {"@type": "Answer", "text": clean(a)}}
            for q, a in pairs
        ],
    }


def render_points(content: str) -> str:
    pts = key_points(content)
    if len(pts) < 2:
        return ""
    lis = "".join(f'<li><a href="#{a_}">{esc(t)}</a></li>' for a_, t in pts[:8])
    return (f'<nav class="key-points" aria-label="本文要点">'
            f'<p class="kp-title">本文要点</p><ol>{lis}</ol></nav>')


def build_page(a: dict, content: str, slug: str, desc: str, cover: str, related: list,
               section: str = SECTION_INSIGHTS) -> str:
    sec = SECTION_META[section]
    url = f"{SITE}/{section}/{slug}.html"
    title = a["title"]
    date = a.get("date", "")
    author = a.get("author") or BRAND
    _faq = faq_ld(content)
    faq_block = (f'<script type="application/ld+json">{json.dumps(_faq, ensure_ascii=False)}</script>'
                 if _faq else '')

    tags = [t for t in a.get("tags", []) if len(t) <= 12 and not t.startswith("一、")]
    ccls = {"GEO": "geo-tag", "数据洞察": "data-insight-tag", "品牌策略": "brand-strategy-tag",
            "品牌活动": "brand-activity-tag"}
    tag_html = "".join(
        f'<span class="article-tag {ccls[t]}">{esc(t)}</span>' if t in ccls
        else f'<span class="article-tag">{esc(t)}</span>' for t in tags)

    article_ld = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": title,
        "description": desc,
        "datePublished": date,
        "dateModified": date,
        "inLanguage": "zh-CN",
        "mainEntityOfPage": {"@type": "WebPage", "@id": url},
        "image": [cover] if cover else [],
        "author": {"@type": "Organization", "name": author, "url": f"{SITE}/vision.html"},
        "publisher": {
            "@type": "Organization",
            "name": BRAND,
            "logo": {"@type": "ImageObject", "url": f"{SITE}/img/logo.svg"},
        },
    }
    crumbs_ld = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "主页", "item": f"{SITE}/"},
            {"@type": "ListItem", "position": 2, "name": sec["name"], "item": f"{SITE}{sec['href']}"},
            {"@type": "ListItem", "position": 3, "name": title, "item": url},
        ],
    }

    related_html = ""
    if related:
        items = "".join(
            f'<li><a href="/{section}/{r["slug"]}.html">{esc(r["title"])}</a></li>' for r in related
        )
        related_html = f'<aside class="related-posts"><h2>继续阅读</h2><ul>{items}</ul></aside>'

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc(title)} - {BRAND}</title>
<meta name="description" content="{esc(desc)}">
<meta name="author" content="{esc(author)}">
<meta name="robots" content="index,follow,max-image-preview:large,max-snippet:-1">
<link rel="canonical" href="{url}">
<link rel="icon" href="/favicon.ico">
<link rel="stylesheet" href="/style.css">
<link rel="stylesheet" href="/footer.css">
<link rel="stylesheet" href="/assets/fontawesome/css/all.min.css">
<link rel="stylesheet" href="/blog.css">
<meta property="og:type" content="article">
<meta property="og:site_name" content="{BRAND}">
<meta property="og:locale" content="zh_CN">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{cover}">
<meta property="article:published_time" content="{date}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(title)}">
<meta name="twitter:description" content="{esc(desc)}">
<meta name="twitter:image" content="{cover}">
<script type="application/ld+json">{json.dumps(article_ld, ensure_ascii=False)}</script>
<script type="application/ld+json">{json.dumps(crumbs_ld, ensure_ascii=False)}</script>
{faq_block}
</head>
<body class="article-page">
<div id="header-placeholder">{load_partial("header.html")}</div>

<main>
<div class="breadcrumb" role="navigation" aria-label="面包屑"><a href="/">主页</a><span>/</span><a href="{sec['href']}">{sec['name']}</a><span>/</span><span>{esc(title)}</span></div>
<article id="article-content">
<div class="article-header">
<h1>{esc(title)}</h1>
<p class="article-meta">发布于 {date} · 作者：{esc(author)}</p>
<div class="article-tags">{tag_html}</div>
</div>
{render_points(content)}
{content}
</article>
{related_html}
<div class="article-footer-nav"><a href="{sec['href']}" class="read-more">&larr; {sec['back']}</a></div>
</main>

<div id="footer-placeholder">{load_partial("footer.html")}</div>
</body>
</html>
"""


def build_insights_page(articles: list, built: list) -> None:
    """把 insights.html 重写成静态列表：内容写在 HTML 里，JS 只做筛选增强。

    GEO 文章不在本页出现——它们是独立栏目，见 build_geo_index()。
    """
    by_id = {b["id"]: b for b in built}
    cats = ["数据洞察", "品牌策略", "品牌活动"]
    listed = [a for a in articles if section_of(a) == SECTION_INSIGHTS]
    geo_count = sum(1 for a in articles if section_of(a) == SECTION_GEO)

    cards = []
    for a in sorted(listed, key=lambda x: x.get("date", ""), reverse=True):
        b = by_id.get(a["id"])
        if not b:
            continue
        tags = [t for t in a.get("tags", []) if len(t) <= 12 and not t.startswith("一、")]
        cats_hit = [c for c in cats if c in tags]
        cls = {"数据洞察": "data-insight-tag", "品牌策略": "brand-strategy-tag", "品牌活动": "brand-activity-tag"}
        chips = "".join(f'<span class="article-tag {cls[c]}">{esc(c)}</span>' for c in cats_hit)
        other = [t for t in tags if t not in cats]
        other_html = "".join(f'<span class="tag-plain">{esc(t)}</span>' for t in other[:4])
        lead = (a.get("summary") or "").strip()
        cards.append(f"""      <article class="article-entry" data-tags="{esc(' '.join(tags))}">
        <h2><a href="/{b['path']}">{esc(a['title'])}</a></h2>
        <p class="article-meta">发布于 <time datetime="{a.get('date','')}">{a.get('date','')}</time> · 作者：{esc(a.get('author') or BRAND)}</p>
        <div class="article-tags">{chips}{other_html}</div>
        <p class="article-summary">{esc(lead)}</p>
        <a href="/{b['path']}" class="read-more">阅读全文 &rarr;</a>
      </article>""")

    ordered = [by_id[a["id"]] for a in sorted(listed, key=lambda x: x.get("date", ""), reverse=True) if a["id"] in by_id]
    today = datetime.date.today().isoformat()
    ld = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "CollectionPage",
                "@id": f"{SITE}/insights.html#page",
                "name": "全域智能洞察",
                "url": f"{SITE}/insights.html",
                "description": "怡亚科技的营销方法论栏目：品牌策略、数据洞察、品牌活动与出海传播，每篇来自真实项目，写清做过什么、踩过哪些坑、可复用的框架。",
                "inLanguage": "zh-CN",
                "dateModified": today,
                "isPartOf": {"@type": "WebSite", "url": f"{SITE}/"},
                "mainEntity": {
                    "@type": "ItemList",
                    "itemListOrder": "https://schema.org/ItemListOrderDescending",
                    "numberOfItems": len(ordered),
                    "itemListElement": [
                        {"@type": "ListItem", "position": i + 1,
                         "url": f"{SITE}/{b['path']}",
                         "name": b["title"],
                         "description": (b.get("summary") or "")[:120],
                         "datePublished": b.get("date")}
                        for i, b in enumerate(ordered)
                    ],
                },
            },
            {
                "@type": "BreadcrumbList",
                "@id": f"{SITE}/insights.html#breadcrumb",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "主页", "item": f"{SITE}/"},
                    {"@type": "ListItem", "position": 2, "name": "全域智能洞察", "item": f"{SITE}/insights.html"},
                ],
            },
        ],
    }

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>全域智能洞察：品牌策略与营销方法论 | {BRAND}</title>
<meta name="description" content="怡亚科技的营销方法论栏目：品牌策略、数据洞察、品牌活动与出海传播。写品牌定位怎么定、IP 怎么建、活动怎么把一次变成一串、出海怎么找媒体，每篇都来自真实项目。目前共 {len(cards)} 篇。">
<meta name="author" content="{BRAND}">
<meta name="robots" content="index,follow,max-image-preview:large,max-snippet:-1">
<link rel="canonical" href="{SITE}/insights.html">
<link rel="icon" href="/favicon.ico">
<link rel="stylesheet" href="/footer.css">
<link rel="stylesheet" href="/style.css">
<link rel="stylesheet" href="/assets/fontawesome/css/all.min.css">
<link rel="stylesheet" href="/blog.css">
<meta property="og:type" content="website">
<meta property="og:site_name" content="{BRAND}">
<meta property="og:locale" content="zh_CN">
<meta property="og:title" content="全域智能洞察：品牌策略与营销方法论">
<meta property="og:description" content="品牌策略、数据洞察、品牌活动与出海传播的实战方法论。">
<meta property="og:url" content="{SITE}/insights.html">
<meta property="og:image" content="{SITE}/img/og-cover.jpg">
<meta property="og:image:alt" content="怡亚科技全域智能洞察栏目">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="{SITE}/img/og-cover.jpg">
<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>
</head>
<body>
<div id="header-placeholder">{load_partial("header.html")}</div>

<main>
  <div class="content-container">
    <h1 class="page-title">全域智能洞察</h1>
    <p class="page-intro">怡亚科技的营销方法论栏目：品牌策略、数据洞察、品牌活动与出海传播。每篇都来自真实项目，写清做过什么、踩过哪些坑、能复用的框架是什么，不做行业趋势综述。目前共 {len(cards)} 篇。</p>
  </div>

  <div class="category-nav" role="tablist" aria-label="按分类筛选">
    <button class="category-btn active" data-filter="all">全部</button>
    <button class="category-btn" data-filter="数据洞察">数据洞察</button>
    <button class="category-btn" data-filter="品牌策略">品牌策略</button>
    <button class="category-btn" data-filter="品牌活动">品牌活动</button>
  </div>

  <div id="article-list">
{chr(10).join(cards)}
  </div>
  <p class="no-articles" id="empty-tip" hidden>该分类下暂无文章。</p>

  <aside class="section-cross">
    <p><strong>GEO（生成式引擎优化）</strong>是独立栏目，不在这个列表里：诊断、KPI、执行与时间表共 {geo_count} 篇，单独放在 <a href="/geo/">GEO 栏目</a>；要直接测自己的官网，去 <a href="https://www.aigce.cn/" target="_blank" rel="noopener">AIGCE</a>。</p>
  </aside>

</main>

<div id="footer-placeholder">{load_partial("footer.html")}</div>

<script>
  document.querySelectorAll('.category-btn').forEach(function (btn) {{
    btn.addEventListener('click', function () {{
      var f = btn.dataset.filter;
      document.querySelectorAll('.category-btn').forEach(function (b) {{ b.classList.remove('active'); }});
      btn.classList.add('active');
      var shown = 0;
      document.querySelectorAll('#article-list .article-entry').forEach(function (card) {{
        var hit = f === 'all' || (card.dataset.tags || '').split(' ').indexOf(f) > -1;
        card.hidden = !hit;
        if (hit) shown++;
      }});
      document.getElementById('empty-tip').hidden = shown > 0;
    }});
  }});
</script>
</body>
</html>
"""
    (ROOT / "insights.html").write_text(html, encoding="utf-8")
    print(f"  ✓ insights.html（{len(cards)} 篇品牌文章，GEO 已移出）")



# GEO 栏目的推荐阅读顺序与每篇的定位（新加文章不在表里时按日期补到末尾）
GEO_ORDER = ["geo01", "geo02", "geo03", "geo04", "geo05"]
GEO_STAGE = {
    "geo01": ("诊断", "先判断该改哪儿，别从写文章开始"),
    "geo02": ("指标", "定清楚什么算有效，免得月底扯皮"),
    "geo03": ("边界", "先划边界，知道哪些不能写进合同"),
    "geo04": ("执行", "决定写什么、发到哪、谁来发"),
    "geo05": ("节奏", "排时间表和预期，三个月能做到哪一步"),
}


def build_geo_index(articles: list, built: list) -> None:
    """生成 /geo/ 栏目首页：GEO 是独立栏目，不混在洞察 blog 里。"""
    by_id = {b["id"]: b for b in built}
    geo = [by_id[i] for i in GEO_ORDER if i in by_id]
    for b in built:  # 兜底：带 GEO 标签但不在预设顺序里的新文章
        if b["section"] == SECTION_GEO and b not in geo:
            geo.append(b)
    if not geo:
        print("  · 没有 GEO 文章，跳过 /geo/")
        return

    rows, items = [], []
    for i, b in enumerate(geo):
        stage, note = GEO_STAGE.get(b["id"], ("", (b.get("summary") or "")[:40]))
        label = f"{i + 1} · {stage}" if stage else str(i + 1)
        rows.append(
            f'          <tr><td>{esc(label)}</td>'
            f'<td><a href="/{b["path"]}">{esc(b["title"])}</a></td>'
            f'<td>{esc(note)}</td></tr>')
        items.append(f"""      <article class="article-entry geo-item">
        <div class="geo-num">{i + 1:02d}</div>
        <div class="geo-body">
          <h2><a href="/{b['path']}">{esc(b['title'])}</a></h2>
          <p class="geo-note">{esc(stage + ' · ' if stage else '')}{esc(note)}</p>
        </div>
      </article>""")

    today = datetime.date.today().isoformat()
    ld = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "CollectionPage",
                "@id": f"{SITE}/geo/#page",
                "name": "GEO · 生成式引擎优化",
                "url": f"{SITE}/geo/",
                "description": "怡亚科技的 GEO 栏目：用 5 篇文章讲清官网诊断、KPI 口径、服务边界、执行链与三个月节奏，附官网可读性检测入口。",
                "inLanguage": "zh-CN",
                "dateModified": today,
                "isPartOf": {"@type": "WebSite", "url": f"{SITE}/"},
                "about": [{"@type": "Thing", "name": "生成式引擎优化",
                           "alternateName": "GEO, Generative Engine Optimization"}],
                "mainEntity": {
                    "@type": "ItemList",
                    "itemListOrder": "https://schema.org/ItemListOrderAscending",
                    "numberOfItems": len(geo),
                    "itemListElement": [
                        {"@type": "ListItem", "position": i + 1,
                         "url": f"{SITE}/{b['path']}", "name": b["title"],
                         "description": GEO_STAGE.get(b["id"], ("", "GEO 方法论"))[1]}
                        for i, b in enumerate(geo)
                    ],
                },
            },
            {
                "@type": "BreadcrumbList",
                "@id": f"{SITE}/geo/#breadcrumb",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "主页", "item": f"{SITE}/"},
                    {"@type": "ListItem", "position": 2, "name": "GEO", "item": f"{SITE}/geo/"},
                ],
            },
        ],
    }

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>GEO 专栏：生成式引擎优化怎么做 | {BRAND}</title>
<meta name="description" content="GEO（生成式引擎优化）是让 AI 在回答里检索到你、引用你、并且说对。怡亚科技的 GEO 栏目用 {len(geo)} 篇文章讲清官网诊断、KPI 口径、服务边界、执行链与三个月节奏，并附官网检测入口。">
<meta name="author" content="{BRAND}">
<meta name="robots" content="index,follow,max-image-preview:large,max-snippet:-1">
<link rel="canonical" href="{SITE}/geo/">
<link rel="icon" href="/favicon.ico">
<link rel="stylesheet" href="/footer.css">
<link rel="stylesheet" href="/style.css">
<link rel="stylesheet" href="/assets/fontawesome/css/all.min.css">
<link rel="stylesheet" href="/blog.css">
<meta property="og:type" content="website">
<meta property="og:site_name" content="{BRAND}">
<meta property="og:locale" content="zh_CN">
<meta property="og:title" content="GEO 专栏：生成式引擎优化怎么做">
<meta property="og:description" content="诊断、KPI、边界、执行与三个月节奏，{len(geo)} 篇文章讲清 GEO 怎么做。">
<meta property="og:url" content="{SITE}/geo/">
<meta property="og:image" content="{SITE}/img/og-cover.jpg">
<meta property="og:image:alt" content="怡亚科技 GEO 专栏">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="{SITE}/img/og-cover.jpg">
<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>
</head>
<body>
<div id="header-placeholder">{load_partial("header.html")}</div>

<main>
  <div class="content-container">
    <h1 class="page-title">GEO · 生成式引擎优化</h1>
    <p class="page-intro">GEO（生成式引擎优化）是指调整网站内容和对外信源，让 AI 在回答问题时能检索到你、引用你，并且说的是对的。它改不了模型怎么想，只改变模型能拿到什么。这个栏目记录我们的做法：先诊断，再定指标，划清边界，然后才是写和发。</p>
  </div>

  <div class="geo-lead">
    <p class="geo-lead-kicker">一句话答案</p>
    <p>GEO 能改的只有三件事：AI 有没有检索到你、检索到之后有没有引用你、引用时说的是不是事实。这三件之外——模型的判断、客户的决策流程——它改不了。所以判断要不要做，只看一条：<strong>你的客户是不是已经在用 AI 问这类问题</strong>。是，就值得做；不是，先别做。</p>
  </div>

  <aside class="topic-strip">
    <div class="topic-copy">
      <p class="topic-kicker">先测一遍自己的站</p>
      <h2>两分钟，看你的官网能不能被 AI 读懂</h2>
      <p>输一个网址，出可读性与可引用性两份报告，不用注册。这是我们做诊断的第一步，也是每次复测的基线。检测与执行在 <strong>AIGCE</strong> 承接，它是怡亚科技的 GEO 服务品牌。</p>
    </div>
    <a class="topic-go" href="https://www.aigce.cn/" target="_blank" rel="noopener">去测一下 <span aria-hidden="true">&rarr;</span></a>
  </aside>

  <section class="geo-read">
    <h2>{len(geo)} 篇，按这个顺序读</h2>
    <p class="geo-read-note">顺序不是随便排的：先知道自己该改哪儿，才知道指标怎么定；知道边界，才不会把做不到的写进合同。跳着读容易只记住结论，不知道结论在什么条件下成立。</p>
    <div class="geo-table-wrap">
      <table class="geo-table">
        <thead>
          <tr><th>顺序</th><th>文章</th><th>解决什么问题</th></tr>
        </thead>
        <tbody>
{chr(10).join(rows)}
        </tbody>
      </table>
    </div>
  </section>

  <div class="geo-list">
{chr(10).join(items)}
  </div>

  <section class="geo-read">
    <h2>这个栏目写什么，不写什么</h2>
    <div class="geo-table-wrap">
      <table class="geo-table">
        <thead>
          <tr><th>写</th><th>不写</th></tr>
        </thead>
        <tbody>
          <tr><td>可复现的流程和判断标准</td><td>模型排名的玄学预测</td></tr>
          <tr><td>我们自己项目里的数字和口径</td><td>没有出处的行业大盘</td></tr>
          <tr><td>什么不该做、什么不该承诺</td><td>「三个月上首页」这类话术</td></tr>
          <tr><td>工具里测出来的原始结果</td><td>换过一遍说法的成功案例</td></tr>
        </tbody>
      </table>
    </div>
  </section>

  <aside class="section-cross">
    <p>栏目里是方法，落到自己站上是另一回事。诊断、内容生产、信源分发与每月复测在 <a href="https://www.aigce.cn/" target="_blank" rel="noopener">AIGCE</a>（怡亚科技的 GEO 服务品牌）承接。能承诺什么、不承诺什么，写在合同里——这份清单就是第 3 篇。</p>
  </aside>
</main>

<div id="footer-placeholder">{load_partial("footer.html")}</div>
</body>
</html>
"""
    geo_dir = ROOT / "geo"
    if not geo_dir.exists():
        geo_dir.mkdir(parents=True)
    (geo_dir / "index.html").write_text(html, encoding="utf-8")
    print(f"  ✓ /geo/（{len(geo)} 篇文章，独立栏目）")



def sync_llms(articles: list, built: list) -> None:
    """让 llms.txt 的文章清单跟着构建自动更新，避免手写漏更新。"""
    f = ROOT / "llms.txt"
    if not f.exists():
        return
    by_id = {b["id"]: b for b in built}
    ins_lines, geo_lines = [], []
    for a in sorted(articles, key=lambda x: x.get("date", ""), reverse=True):
        b = by_id.get(a["id"])
        if not b:
            continue
        lead = (a.get("summary") or "").strip()
        if len(lead) > 60:
            lead = lead[:58] + "…"
        line = f'- [{a["title"]}]({SITE}/{b["path"]})：{lead}'
        (geo_lines if b["section"] == SECTION_GEO else ins_lines).append(line)
    block = ("## 内容（全域智能洞察）\n\n" + "\n".join(ins_lines)
             + "\n\n## 内容（GEO 专栏）\n\n" + "\n".join(geo_lines))
    text = f.read_text(encoding="utf-8")
    head = text.split("## 内容（全域智能洞察）")[0]
    tail = "## 引用说明"
    rest = text.split(tail, 1)[1] if tail in text else ""
    f.write_text(head + block + "\n\n" + tail + rest, encoding="utf-8")
    print(f"  ✓ llms.txt 已同步（洞察 {len(ins_lines)} 篇 / GEO {len(geo_lines)} 篇）")



def build_sitemap_page() -> None:
    """生成人能看的网站地图 /sitemap.html（机器那份是 sitemap.xml）。"""
    groups = [
        ("主要页面", ["index.html", "work.html", "vision.html", "contact.html"]),
        ("服务", ["services/index.html"] + sorted(
            f"services/{x.name}" for x in (ROOT / "services").glob("*.html") if x.name != "index.html")),
        ("GEO", ["geo/index.html"] + sorted(
            f"geo/{x.name}" for x in (ROOT / "geo").glob("*.html") if x.name != "index.html")),
        ("全域智能洞察", ["insights.html"] + sorted(
            f"insights/{x.name}" for x in (ROOT / "insights").glob("*.html"))),
    ]
    names = {
        "index.html": "首页",
        "work.html": "全域营销案例",
        "vision.html": "关于我们",
        "contact.html": "联系我们",
        "services/index.html": "服务总览",
        "insights.html": "全域智能洞察",
        "geo/index.html": "GEO 专栏",
    }

    def label(path: str) -> str:
        if path in names:
            return names[path]
        f = ROOT / path
        if not f.exists():
            return ""
        html = f.read_text(encoding="utf-8")
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
        if h1:
            return re.sub(r"<[^>]+>", "", h1.group(1)).strip()
        t = re.search(r"<title>(.*?)</title>", html, re.S)
        return re.sub(r"\s+-\s+怡亚科技.*$", "", t.group(1)).strip() if t else path

    def url(path: str) -> str:
        if path == "index.html":
            return f"{SITE}/"
        if path.endswith("index.html"):
            return f"{SITE}/{path[:-11]}"
        return f"{SITE}/{path}"

    blocks = []
    for title, items in groups:
        lis = []
        for it in items:
            if not (ROOT / it).exists():
                continue
            lis.append(f'        <li><a href="{url(it)}">{esc(label(it))}</a></li>')
        if lis:
            blocks.append(f"      <h2>{title}</h2>\n      <ul>\n" + "\n".join(lis) + "\n      </ul>")

    ld = {
        "@context": "https://schema.org",
        "@type": "WebPage",
        "name": "网站地图",
        "url": f"{SITE}/sitemap.html",
        "inLanguage": "zh-CN",
        "isPartOf": {"@type": "WebSite", "url": f"{SITE}/"},
    }

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>网站地图 - 全部页面导航 | {BRAND}</title>
<meta name="description" content="怡亚科技官网的完整页面索引：主要页面、四项服务、全域智能洞察文章，一页找到全部内容。">
<meta name="author" content="{BRAND}">
<meta name="robots" content="index,follow">
<link rel="canonical" href="{SITE}/sitemap.html">
<link rel="icon" href="/favicon.ico">
<link rel="stylesheet" href="/style.css">
<link rel="stylesheet" href="/assets/fontawesome/css/all.min.css">
<link rel="stylesheet" href="/sitemap.css">
<meta property="og:type" content="website">
<meta property="og:site_name" content="{BRAND}">
<meta property="og:title" content="网站地图 | {BRAND}">
<meta property="og:url" content="{SITE}/sitemap.html">
<meta property="og:image" content="{SITE}/img/og-cover.jpg">
<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>
</head>
<body>
<div id="header-placeholder">{load_partial("header.html")}</div>

<main class="sitemap-page">
  <h1>网站地图</h1>
  <p class="lead">这里列出站内所有页面。要了解我们做什么，从「服务」开始；想看方法论，去「全域智能洞察」。</p>
{chr(10).join(blocks)}
</main>

<div id="footer-placeholder">{load_partial("footer.html")}</div>
</body>
</html>
"""
    (ROOT / "sitemap.html").write_text(html, encoding="utf-8")
    print(f"  ✓ sitemap.html（{sum(len(b) for b in blocks) // 60} 组页面）")


def main():
    index_path = ROOT / "articles-index.json"
    articles = json.loads(index_path.read_text(encoding="utf-8"))
    out_dir = ROOT / "insights"
    if not out_dir.exists():
        out_dir.mkdir(parents=True)

    built = []
    for a in articles:
        src = ROOT / a["contentFile"]
        if not src.exists():
            print(f"  ! 找不到正文 {src}")
            continue
        built.append({"id": a["id"], "slug": slugify(a["id"]),
                      "title": a["title"], "date": a.get("date", ""),
                      "summary": a.get("summary", ""),
                      "section": section_of(a),
                      "path": f"{section_of(a)}/{slugify(a['id'])}.html"})

    # 第二轮才写页面，因为「继续阅读」需要全部 slug
    for b in built:
        a = next(x for x in articles if x["id"] == b["id"])
        src = ROOT / a["contentFile"]
        raw = src.read_text(encoding="utf-8")
        content = extract_content(raw, a["title"])
        content = materialize_base64(content, a["id"])
        content = fix_image_paths(content)
        for path in {m.group(1) for m in re.finditer(r'src="(/img/[^"]+)"', content)}:
            p = ROOT / path.lstrip("/")
            if p.exists():
                new = optimize_image(p)
                if new != p:
                    content = content.replace(path, "/" + new.relative_to(ROOT).as_posix())
        content = add_image_attrs(content, a["title"])

        desc = (a.get("summary") or plain_text(content))[:150].replace('"', "“")
        # og:image 必须是 jpg/png——微信、Facebook 不支持 webp 摘要图
        cover = "/img/og-cover.jpg"
        first = re.search(r'src="(/img/[^"]+\.(?:png|jpg|jpeg))"', content)
        if first:
            cover = first.group(1)
        cover = SITE + cover

        # 延伸阅读只在同栏目里找：GEO 推 GEO，blog 推 blog
        related = [r for r in built if r["id"] != b["id"] and r["section"] == b["section"]][:3]
        html = build_page(a, content, b["slug"], desc, cover, related, b["section"])
        sect_dir = ROOT / b["section"]
        if not sect_dir.exists():
            sect_dir.mkdir(parents=True)
        (sect_dir / f"{b['slug']}.html").write_text(html, encoding="utf-8")
        print(f"  ✓ /{b['path']}  ({len(html) // 1024}KB, 正文约 {len(plain_text(content))} 字)")

    # sitemap
    pages = [("", "1.0", "weekly"), ("services/", "0.9", "monthly"),
             ("sitemap.html", "0.4", "monthly"),
             ("insights.html", "0.9", "weekly"),
             ("geo/", "0.9", "weekly"),
             ("vision.html", "0.7", "monthly"), ("contact.html", "0.7", "monthly"),
             ("work.html", "0.6", "monthly")]
    for slug in ("brand-strategy", "brand-activation", "content-operation",
                 "immersive-experience", "digital-human"):
        if (ROOT / "services" / f"{slug}.html").exists():
            pages.append((f"services/{slug}.html", "0.8", "monthly"))
    urls = [f"""  <url>
    <loc>{SITE}/{p}</loc>
    <lastmod>{__import__("datetime").date.today().isoformat()}</lastmod>
    <changefreq>{cf}</changefreq>
    <priority>{pr}</priority>
  </url>""" for p, pr, cf in pages]
    for b in built:
        if b["id"] in UNPUBLISHED:
            continue
        urls.append(f"""  <url>
    <loc>{SITE}/{b['path']}</loc>
    <lastmod>{b['date'] or __import__("datetime").date.today().isoformat()}</lastmod>
    <changefreq>monthly</changefreq>
    <priority>0.8</priority>
  </url>""")
    sitemap = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' \
        + "\n".join(urls) + "\n</urlset>\n"
    (ROOT / "sitemap.xml").write_text(sitemap, encoding="utf-8")
    print(f"  ✓ sitemap.xml（{len(urls)} 条）")

    # 供 insights.html 静态列表使用
    (ROOT / "scripts" / "articles-built.json").write_text(
        json.dumps(built, ensure_ascii=False, indent=2), encoding="utf-8")

    build_insights_page(articles, built)
    build_geo_index(articles, built)
    sync_llms(articles, built)
    build_sitemap_page()


if __name__ == "__main__":
    main()

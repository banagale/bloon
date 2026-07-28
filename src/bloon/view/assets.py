"""Inlined stylesheet, script, and glyph set for the rendered page.

Everything the page needs travels inside the document. There is no CDN, no web
font, no external stylesheet, and no remote image, which is what makes a page
work offline, survive as a static artifact, and satisfy the restrictive CSP in
:data:`bloon.view.safety.CONTENT_SECURITY_POLICY`.

Three properties of this file are load-bearing:

**The stylesheet is authored mobile-first.** Its base rules -- everything
outside a media query -- produce the phone layout. Wider layouts exist only
inside ``min-width`` queries. That is not a stylistic preference: it is the
only authoring order in which the phone case cannot be an afterthought, and
:mod:`tests.test_view_render` asserts it mechanically.

**There is no global ``overflow-x: hidden``.** It would mask exactly the
defects a 320px check exists to catch, and an ancestor overflow container
breaks ``position: sticky`` descendants in some engines, which would silently
kill the top bar. Overflow is contained where it originates: scroll containers
for code and tables, ``min-width: 0`` on grid and flex children, and
``overflow-wrap: anywhere`` in prose.

**Collapse and filtering are CSS, not JavaScript.** Expanding a clamped
document and hiding checkpoint entries run on ``:checked`` sibling selectors,
so both work with scripting disabled. JavaScript is left with the two things
that genuinely require it: the theme toggle and clipboard copy.

Glyphs are text, not SVG. The product is terminal-native, a glyph costs three
bytes where a sprite costs hundreds, and every one of them scales with the
text and inherits its color.
"""

from __future__ import annotations

import re

__all__ = ["GLYPHS", "PAGE_CSS", "PAGE_JS", "THEME_BOOT_JS", "asset_bytes"]

#: UI glyphs. Status glyphs live in :mod:`bloon.view.status`, since they are
#: part of the status domain rather than of the page chrome.
GLYPHS: dict[str, str] = {
    "parent": "↑",
    "search": "⌕",
    "theme": "◐",
    "contents": "☰",
    "permalink": "¶",
    "checkpoint": "⌗",
    "external": "↗",
    "download": "⤓",
    "blocked": "⊘",
    "blocks": "→",
    "relates_to": "↔",
    "spawned_from": "⤴",
    "duplicates": "⧉",
    "separator": "·",
}


_AUTHORED_CSS = """
:root{
color-scheme:light dark;
--bg:#fbfaf8;--bg-raised:#ffffff;--bg-doc:#fffef9;--border:#e6e3dd;
--text:#1b1a18;--text-muted:#6a6862;--text-faint:#98958d;
--accent:#b8472a;--accent-soft:#f3e2da;--code-bg:#f4f2ee;
--open:#5c6672;--prog:#1f6ab0;--block:#a8243f;--done:#1d7a4c;--faint:#98958d;
--ui:-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;
--mono:ui-monospace,"SF Mono","JetBrains Mono",Menlo,monospace;
--bar:52px;--r:6px
}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){
--bg:#17171a;--bg-raised:#1f1f23;--bg-doc:#1c1c1f;--border:#2e2e35;
--text:#e9e7e3;--text-muted:#9a978f;--text-faint:#6a6862;
--accent:#f0845c;--accent-soft:#33221b;--code-bg:#131316;
--open:#8e99a6;--prog:#5fa8e8;--block:#f07a90;--done:#4fbe86;--faint:#6a6862
}}
:root[data-theme=dark]{
--bg:#17171a;--bg-raised:#1f1f23;--bg-doc:#1c1c1f;--border:#2e2e35;
--text:#e9e7e3;--text-muted:#9a978f;--text-faint:#6a6862;
--accent:#f0845c;--accent-soft:#33221b;--code-bg:#131316;
--open:#8e99a6;--prog:#5fa8e8;--block:#f07a90;--done:#4fbe86;--faint:#6a6862
}

*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:400 16px/1.58 var(--ui);
overflow-wrap:anywhere;touch-action:manipulation}
a{color:var(--accent);text-underline-offset:2px}
a:hover{text-decoration:none}
button{font:inherit;color:inherit}
img{max-width:100%;height:auto}
h1,h2,h3,h4,p,ul,ol,dl,dd,figure{margin:0}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:2px}
.vh{position:absolute!important;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;
clip:rect(0 0 0 0);white-space:nowrap;border:0}
.skip{position:absolute;left:-9999px;top:0;z-index:60;background:var(--bg-raised);
border:1px solid var(--accent);border-radius:var(--r);padding:10px 14px}
.skip:focus{left:8px;top:8px}
@media (prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important;
scroll-behavior:auto!important}}

.topbar{position:sticky;top:0;z-index:30;display:flex;align-items:center;gap:6px;
min-height:var(--bar);background:var(--bg-raised);border-bottom:1px solid var(--border);
padding:4px calc(10px + env(safe-area-inset-right)) 4px calc(10px + env(safe-area-inset-left))}
.crumbs{display:flex;align-items:center;gap:6px;flex:1;min-width:0;
font:13px/1.3 var(--mono);color:var(--text-muted)}
.crumbs a{color:var(--text-muted);text-decoration:none}
.crumbs a:hover{color:var(--accent)}
.sep{color:var(--text-faint)}
.crumb-proj,.crumb-title{display:none}
.crumb-cur{color:var(--text);white-space:nowrap}
.bar-btn{display:inline-flex;align-items:center;justify-content:center;flex:none;
min-width:44px;min-height:44px;padding:0 8px;border:0;border-radius:var(--r);
background:none;color:var(--text-muted);text-decoration:none;cursor:pointer;font-size:17px}
.bar-btn:hover{background:var(--accent-soft);color:var(--accent)}
.parent-link{max-width:12ch;min-width:0;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap;font:13px var(--mono);justify-content:flex-start}
.search-form{display:none}
.search-form input{width:15ch;min-height:36px;padding:4px 10px;border:1px solid var(--border);
border-radius:999px;background:var(--bg);color:var(--text);font:14px var(--ui)}

.wrap{padding:16px 16px 72px}
.layout{display:block}
.identity{min-width:0}
.col-main{min-width:0}

.task-id{margin:0 0 6px}
.copy-id{display:inline-flex;align-items:center;min-height:44px;margin-left:-8px;padding:0 8px;
font:14px var(--mono);color:var(--text-muted);background:none;border:1px solid transparent;
border-radius:var(--r);cursor:pointer}
.copy-id:hover{color:var(--accent);border-color:var(--border)}
.title{font:600 22px/1.22 var(--ui);letter-spacing:-.01em;margin:0 0 12px}
.pills{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px}
.pill{display:inline-flex;align-items:center;gap:6px;padding:3px 11px;border-radius:999px;
border:1px solid var(--border);background:var(--bg-raised);font-size:13px;line-height:1.5;
white-space:nowrap}
.pill .g{font-size:12px}
.status-open{color:var(--open);border-color:var(--open)}
.status-in-progress{color:var(--prog);border-color:var(--prog)}
.status-blocked{color:var(--block);border-color:var(--block)}
.status-done{color:var(--done);border-color:var(--done)}
.status-dropped,.status-unknown{color:var(--faint);border-color:var(--border)}
.pill-priority{color:var(--text-muted);font-family:var(--mono)}
.g-open{color:var(--open)}.g-in-progress{color:var(--prog)}.g-blocked{color:var(--block)}
.g-done{color:var(--done)}.g-dropped,.g-unknown{color:var(--faint)}
.blockers{margin:0 0 8px;padding:0;list-style:none}
.blockers li{display:flex;align-items:center;flex-wrap:wrap;gap:6px;min-height:44px;
color:var(--block);font-size:15px}
.blockers a{color:var(--block)}
.blockers .b-title{color:var(--text-muted);font-size:14px}
.note{margin:0 0 8px;font-size:14px;color:var(--text-muted)}
.statestrip{margin:0;font-size:13px;line-height:1.45;color:var(--text-muted)}
.statestrip .sep{margin:0 5px}

.rail{margin:16px 0 0;padding:12px 14px;border:1px solid var(--border);border-radius:var(--r);
background:var(--bg-raised);min-width:0}
.meta{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:5px 12px;
margin:0;font-size:13px;line-height:1.45}
.meta dt{color:var(--text-muted)}
.meta dd{margin:0;min-width:0}
.rail-block{margin-top:12px;padding-top:10px;border-top:1px solid var(--border)}
.rail-label{font:12px var(--mono);color:var(--text-muted);margin:0 0 6px}
.qualifier{font:11px var(--mono);color:var(--text-faint);white-space:nowrap}
.tags{display:flex;flex-wrap:wrap;gap:4px 10px;margin:0;padding:0;list-style:none;font-size:13px}
.tags li{color:var(--text-muted)}
.refs{margin:0;padding:0;list-style:none;font-size:13px}
/* Padding, not min-height. Baseline alignment puts items at the cross-start
   edge, so a 14px row inside a 44px box sat 4px from the top with 26px of dead
   space under it. Symmetric padding reaches the same 44px tap target with the
   content actually centered in it. */
.refs li{display:flex;gap:6px;align-items:baseline;padding:15px 0}
/* flex:none is load-bearing. body sets overflow-wrap:anywhere, so a flex item
   allowed to shrink has a min-content width of one character: beside a long URL
   the type column collapsed and "url" rendered as three stacked letters. */
.refs .r-type{flex:none;color:var(--text-faint);font:12px var(--mono)}
.refs .r-text{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.refs a{display:inline-flex;align-items:baseline;gap:4px;min-width:0;max-width:100%}
.refs .r-ext{flex:none}

.contents{display:none;margin-top:12px;padding-top:10px;border-top:1px solid var(--border)}
.contents:target{display:block}
.contents ul{list-style:none;margin:0;padding:0}
.contents a{display:flex;align-items:center;min-height:44px;font-size:14px;
color:var(--text-muted);text-decoration:none}
.contents a:hover{color:var(--accent)}
.contents .close{font:12px var(--mono);color:var(--text-faint)}

.section{margin:32px 0 0;min-width:0}
.mode-break{margin-top:44px;padding-top:44px;border-top:1px solid var(--border)}
.section-label{display:flex;flex-wrap:wrap;align-items:baseline;gap:10px;margin:0 0 10px;
font:400 12px/1.5 var(--mono);color:var(--text-muted)}
.section-meta{color:var(--text-faint)}
.section-label a{color:var(--text-faint);text-decoration:none}
.section-label a:hover{color:var(--accent)}
.jump{margin-left:auto}

.prose{font-size:16px;line-height:1.58}
.prose>:first-child{margin-top:0}
.prose>:last-child{margin-bottom:0}
.prose p,.prose ul,.prose ol,.prose blockquote,.prose pre,.prose dl{margin:0 0 12px}
.prose ul,.prose ol{padding-left:22px}
.prose li{margin:3px 0}
.prose li>ul,.prose li>ol{margin:3px 0}
.prose h1,.prose h2,.prose h3,.prose h4,.prose h5{font-weight:600;line-height:1.3;margin:20px 0 8px}
.prose h1{font-size:20px}.prose h2{font-size:18px}.prose h3{font-size:16px}
.prose h4,.prose h5{font-size:15px}
.prose hr{border:0;border-top:1px solid var(--border);margin:16px 0}
.prose code{font:13px/1.5 var(--mono);background:var(--code-bg);padding:1px 4px;border-radius:4px}
.prose pre{background:var(--code-bg);border:1px solid var(--border);border-radius:var(--r);
padding:12px;overflow-x:auto;max-width:100%}
.prose pre code{background:none;padding:0;white-space:pre}
.prose blockquote{border-left:3px solid var(--border);padding-left:12px;color:var(--text-muted)}
.prose table{border-collapse:collapse;font-size:14px}
.prose th,.prose td{border:1px solid var(--border);padding:6px 10px;text-align:left;
vertical-align:top}
.prose th{background:var(--code-bg)}
.prose input[type=checkbox]{margin-right:6px}
.table-wrap{overflow-x:auto;max-width:100%;margin:0 0 12px}
.unsafe-link,.unsafe-image{color:var(--text-muted);text-decoration:line-through}
.task-link{font-family:var(--mono);font-size:.95em}

.clampable{position:relative}
.clamp-toggle{position:absolute;width:1px;height:1px;opacity:0}
.clamp{position:relative;overflow:hidden}
.clamp::after{content:"";position:absolute;left:0;right:0;bottom:0;height:56px;
pointer-events:none;background:linear-gradient(to bottom,transparent,var(--bg))}
.c240{max-height:240px}.c320{max-height:320px}.c400{max-height:400px}
.clamp-toggle:checked~.clamp{max-height:none}
.clamp-toggle:checked~.clamp::after{display:none}
.expand{display:inline-flex;align-items:center;min-height:44px;margin-top:6px;padding:0 12px;
font:13px var(--mono);color:var(--accent);background:var(--bg-raised);
border:1px solid var(--border);border-radius:var(--r);cursor:pointer}
.clamp-toggle:focus-visible~.expand{outline:2px solid var(--accent);outline-offset:2px}
.clamp-toggle:checked~.expand .more{display:none}
.expand .less{display:none}
.clamp-toggle:checked~.expand .less{display:inline}

.card{padding:14px 16px;border:1px solid var(--border);border-radius:var(--r);
background:var(--bg-raised)}
.criteria{border-left:3px solid var(--accent);padding-left:14px}
.frontmatter{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:2px 10px;
margin:0 0 10px;font:12px/1.5 var(--mono);color:var(--text-muted)}
.frontmatter dd{margin:0}
.mode-chip{display:inline-block;margin-left:6px;padding:0 6px;border:1px solid var(--border);
border-radius:999px;font:11px/1.7 var(--mono);color:var(--text-muted);white-space:nowrap}
.empty{margin:0;padding-left:14px;border-left:3px solid var(--border);
color:var(--text-muted);font-size:14px}
.stale{margin:0 0 18px;padding:10px 14px;border:1px solid var(--accent);
border-radius:var(--r);background:var(--accent-soft);font-size:14px}
.cmd-copy{padding:1px 5px;border:0;border-bottom:1px dotted var(--text-faint);border-radius:4px;
background:var(--code-bg);font:0.88em var(--mono);cursor:pointer}

.doc{border:1px solid var(--border);border-radius:10px;background:var(--bg-doc);overflow:hidden}
.doc-head{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;padding:8px 12px;
border-bottom:1px solid var(--border);background:var(--bg-raised)}
.chip{padding:1px 6px;border:1px solid var(--accent);border-radius:4px;
font:11px/1.7 var(--mono);color:var(--accent)}
.doc-name{font:13px var(--mono);min-width:0;overflow:hidden}
/* Middle ellipsis that responds to the column instead of to a character budget:
   the stem elides against whatever width is left, the extension never does. */
.fn{display:inline-flex;max-width:100%;min-width:0;vertical-align:bottom}
.fn-stem{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.fn-ext{flex:none}
.doc-size{font-size:12px;color:var(--text-muted)}
.doc-actions{display:flex;gap:4px;margin-left:auto}
.doc-action{display:inline-flex;align-items:center;gap:5px;min-height:44px;padding:0 10px;
border-radius:var(--r);font-size:13px;text-decoration:none}
.doc-action:hover{background:var(--accent-soft)}
.doc-body{padding:14px 16px}
.doc-body .clamp::after{background:linear-gradient(to bottom,transparent,var(--bg-doc))}
.doc-image{padding:0;background:var(--code-bg);text-align:center}
.doc-image img{display:block;margin:0 auto}
.doc-why{margin:0;padding:14px 16px;font-size:14px;color:var(--text-muted)}

.rows{list-style:none;margin:0;padding:0;border-top:1px solid var(--border)}
.rows li{border-bottom:1px solid var(--border)}
.row{display:flex;align-items:center;flex-wrap:wrap;gap:2px 10px;width:100%;min-height:44px;
padding:8px 4px;color:inherit;text-decoration:none}
a.row:hover{background:var(--accent-soft)}
.row-id{flex:none;font:13px var(--mono);color:var(--text-muted)}
.row-title{flex:1 1 14ch;min-width:0}
.row-note{display:block;font:12px/1.5 var(--mono);color:var(--text-muted);margin-top:2px}
.row-kind{flex:none;font:12px var(--mono);color:var(--text-muted);min-width:9ch}
.row-status{flex:none;margin-left:auto;font-size:12px;color:var(--text-muted)}
.row.inert{color:var(--text-muted)}
.done-row .row-title{color:var(--text-muted)}
.group{border-bottom:1px solid var(--border)}
.group>summary{display:flex;align-items:center;gap:8px;min-height:44px;padding:8px 4px;
list-style:none;cursor:pointer;font:13px var(--mono);color:var(--text-muted)}
.group>summary::-webkit-details-marker{display:none}
.group>summary::before{content:"\\25B8";color:var(--text-faint)}
.group[open]>summary::before{content:"\\25BE"}
.group .rows{border-top:0}
.group .rows li:last-child{border-bottom:0}

.cp-toggle{position:absolute;width:1px;height:1px;opacity:0}
.filter{display:inline-flex;align-items:center;gap:8px;min-height:44px;
font-size:13px;color:var(--text-muted);cursor:pointer}
.filter .box{width:15px;height:15px;border:1px solid var(--border);border-radius:3px;
background:var(--bg-raised)}
.cp-toggle:checked~.filter .box{background:var(--accent);border-color:var(--accent)}
.cp-toggle:focus-visible~.filter .box{outline:2px solid var(--accent);outline-offset:2px}
.cp-toggle:checked~.timeline .cp{display:none}
.timeline{list-style:none;margin:0;padding:0}
.comment{padding:14px 0;border-top:1px solid var(--border);min-width:0}
.comment:first-child{border-top:0}
.comment:target{background:var(--accent-soft);border-radius:var(--r)}
.c-meta{display:flex;align-items:baseline;gap:8px;margin:0 0 6px;
font:12px var(--mono);color:var(--text-muted)}
.permalink{color:var(--text-faint);text-decoration:none;padding:0 4px}
.permalink:hover{color:var(--accent)}
.cp{padding:6px 0}
.cp .c-meta{margin:0}
.cp .c-body{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
font-size:14px;color:var(--text-muted)}
.cp-tag{color:var(--text-faint)}

.foot{padding:24px 16px calc(32px + env(safe-area-inset-bottom));
border-top:1px solid var(--border);font:12px var(--mono);color:var(--text-faint)}
.foot a{color:var(--text-muted)}
.toast{position:fixed;left:50%;bottom:calc(20px + env(safe-area-inset-bottom));
transform:translateX(-50%) translateY(8px);padding:8px 14px;border-radius:999px;
background:var(--text);color:var(--bg);font-size:14px;opacity:0;pointer-events:none;
transition:opacity .15s,transform .15s;z-index:60}
.toast.on{opacity:1;transform:translateX(-50%) translateY(0)}
pre.has-copy{position:relative}
.code-copy{position:absolute;top:6px;right:6px;padding:2px 7px;border:1px solid var(--border);
border-radius:4px;background:var(--bg-raised);color:var(--text-muted);
font:11px var(--mono);cursor:pointer}

.index-list{list-style:none;margin:0;padding:0;border-top:1px solid var(--border)}
.index-list li{border-bottom:1px solid var(--border)}
.big-search{display:flex;gap:8px;margin:0 0 8px}
.big-search input{flex:1;min-width:0;min-height:44px;padding:8px 14px;font:16px var(--ui);
border:1px solid var(--border);border-radius:999px;background:var(--bg-raised);color:var(--text)}
.big-search button{min-height:44px;padding:0 16px;border:1px solid var(--border);
border-radius:999px;background:var(--bg-raised);color:var(--accent);cursor:pointer}

@media (min-width:600px){
.wrap{padding:24px 24px 80px}
.crumb-proj{display:inline}
.parent-link{max-width:26ch}
.search-form{display:flex;align-items:center}
.search-link{display:none}
.prose{max-width:68ch}
.meta{grid-template-columns:max-content minmax(0,1fr) max-content minmax(0,1fr)}
.title{font-size:24px}
}

@media (min-width:900px){
.wrap{padding:28px 32px 96px}
.layout{display:grid;grid-template-columns:minmax(0,1fr) 260px;column-gap:40px;
align-items:start}
.identity{grid-column:1;grid-row:1}
.rail{grid-column:2;grid-row:1/span 2;position:sticky;top:calc(var(--bar) + 16px);
margin-top:0;max-height:calc(100dvh - var(--bar) - 32px);overflow-y:auto}
.col-main{grid-column:1;grid-row:2}
.title{font-size:28px}
.crumb-title{display:inline;margin-left:6px;max-width:24ch;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap}
.meta{grid-template-columns:max-content minmax(0,1fr)}
.contents{display:block}
.contents a{min-height:36px;font-size:13px}
.contents .close{display:none}
.comment{border-left:1px solid var(--border);padding-left:16px}
.comment>article{display:grid;grid-template-columns:104px minmax(0,1fr);column-gap:20px;
align-items:baseline}
.c-meta{flex-wrap:wrap;gap:2px 6px;margin:0}
}

@media (min-width:1200px){
.wrap{max-width:1360px;margin:0 auto;padding:32px 48px 120px}
/* The bar has room to spare here; a parent clipped to 24ch was a phone budget
   applied to a desktop. */
.crumb-title{max-width:52ch}
.parent-link{max-width:none}
}

@media print{
:root{--bg:#fff;--bg-raised:#fff;--bg-doc:#fff;--text:#000;--text-muted:#3a3a38;
--border:#c8c6c2;--code-bg:#f3f3f1;--accent:#8f3520;color-scheme:light}
.topbar,.contents,.expand,.filter,.copy-id,.doc-actions,.toast,.skip,.code-copy{display:none!important}
.clamp{max-height:none!important;overflow:visible!important}
.clamp::after{display:none!important}
.group>summary{color:#000}
.group>*{display:block!important}
.cp .c-body{white-space:normal;overflow:visible}
body{font-size:11pt}
a{color:#000}
}
"""


def _strip_comments(css: str) -> str:
    """Drop ``/* ... */`` before the stylesheet ships.

    The rationale in this file is written for whoever changes it next, and that
    is worth real space in the source. It is worth nothing in the payload, where
    it was costing ~800 bytes on every page against a 20 KB budget. Nothing here
    puts a comment marker inside a string or a ``content:`` value, so a plain
    strip is sound; :func:`asset_bytes` measures what actually ships.
    """
    return re.sub(r"\n{2,}", "\n", re.sub(r"/\*.*?\*/", "", css, flags=re.S))


PAGE_CSS = _strip_comments(_AUTHORED_CSS)


#: Runs in ``<head>`` so a stored preference applies before first paint. A
#: reader on a dark-mode phone must never get a white flash.
THEME_BOOT_JS = """
try{var t=localStorage.getItem('bloon-theme');
if(t){document.documentElement.setAttribute('data-theme',t)}}catch(e){}
"""


#: Age, in minutes, past which a static page announces that it is a snapshot.
#: Sized so the ordinary case (click the link the moment it is printed) stays
#: silent, while a link clicked after stepping away says so. A served page is
#: rendered per request, so its age at load is ~0 and the banner never fires.
STALE_MINUTES = 15

#: Everything else the page can do without: theme toggle, clipboard copy, the
#: four keyboard shortcuts, and the snapshot-age banner. Collapse and
#: checkpoint filtering are CSS, so nothing here is required to read the page.
PAGE_JS = ("""
(function(){
'use strict';
var d=document,root=d.documentElement,KEY='bloon-theme',toast,timer;
function say(m){
if(!toast){toast=d.createElement('div');toast.className='toast';
toast.setAttribute('role','status');d.body.appendChild(toast)}
toast.textContent=m;toast.classList.add('on');clearTimeout(timer);
timer=setTimeout(function(){toast.classList.remove('on')},1600)}
function copy(text,msg){
function done(){say(msg)}
function fallback(){
var a=d.createElement('textarea');a.value=text;a.setAttribute('readonly','');
a.style.position='fixed';a.style.opacity='0';d.body.appendChild(a);a.select();
try{d.execCommand('copy');done()}catch(e){}d.body.removeChild(a)}
if(navigator.clipboard&&navigator.clipboard.writeText){
navigator.clipboard.writeText(text).then(done,fallback)}else{fallback()}}
var toggle=d.querySelector('.theme-toggle');
if(toggle){toggle.addEventListener('click',function(){
var cur=root.getAttribute('data-theme'),dark;
dark=cur?cur==='dark':(window.matchMedia&&matchMedia('(prefers-color-scheme:dark)').matches);
var next=dark?'light':'dark';
root.setAttribute('data-theme',next);
try{localStorage.setItem(KEY,next)}catch(e){}
toggle.setAttribute('aria-label',next==='dark'?'Switch to light theme':'Switch to dark theme')})}
d.addEventListener('click',function(e){
var el=e.target&&e.target.closest?e.target.closest('[data-copy]'):null;
if(el){e.preventDefault();copy(el.getAttribute('data-copy'),el.getAttribute('data-copied')||'Copied')}});
var blocks=d.querySelectorAll('pre>code');
for(var i=0;i<blocks.length;i++){
var pre=blocks[i].parentNode,b=d.createElement('button');
b.type='button';b.className='code-copy';b.textContent='copy';
b.setAttribute('data-copy',blocks[i].textContent);
b.setAttribute('data-copied','Code copied');
pre.classList.add('has-copy');pre.appendChild(b)}
d.addEventListener('keydown',function(e){
if(e.metaKey||e.ctrlKey||e.altKey)return;
var t=e.target,n=t&&t.tagName;
if(n==='INPUT'||n==='TEXTAREA'||n==='SELECT'||(t&&t.isContentEditable))return;
var k=e.key,el;
if(k==='u'){el=d.querySelector('.parent-link');if(el){e.preventDefault();location.href=el.href}}
else if(k==='y'){var id=root.getAttribute('data-task-id');
if(id){e.preventDefault();copy(id,'Copied '+id)}}
else if(k==='l'){el=d.querySelector('.jump');
if(el){e.preventDefault();location.hash=el.getAttribute('href')}}
else if(k==='/'){el=d.querySelector('.search-form input');if(el){e.preventDefault();el.focus()}}});
var sn=root.getAttribute('data-snapshot-ms'),sb=d.getElementById('stale');
if(sn&&sb){var m=(Date.now()-Number(sn))/6e4;
if(m>=__STALE_MINUTES__){var U=[[1440,'day'],[60,'hour'],[1,'minute']],i,n;
for(i=0;i<3;i++){if(m>=U[i][0]){n=Math.floor(m/U[i][0]);
sb.querySelector('.stale-age').textContent=n+' '+U[i][1]+(n>1?'s':'');break}}
sb.hidden=false}}
})();
""".replace("__STALE_MINUTES__", str(STALE_MINUTES)))


def asset_bytes() -> int:
    """Total inline CSS + JS weight in bytes. The budget is 20 KB."""
    return len(
        (PAGE_CSS + PAGE_JS + THEME_BOOT_JS).encode("utf-8")
    )

"""Build a 10-slide overview of CodeGraph and the Code Understanding Agent."""

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt


OUT = Path(__file__).resolve().parents[1] / "CodeGraph_Code_Understanding_Agent.pptx"
W, H = 13.333, 7.5
FONT = "Aptos"
DISPLAY = "Aptos Display"

INK = "142729"
INK_2 = "20383A"
PAPER = "F3F4EE"
WHITE = "FFFFFF"
MINT = "68C6B1"
CORAL = "F47B5E"
GOLD = "E8BC58"
BLUE = "83A9D1"
MUTED = "687A79"
LINE = "D7DED7"
PALE_MINT = "E3F1EC"
PALE_GOLD = "F7F0DB"
PALE_CORAL = "F7E7E1"


def color(value):
    return RGBColor.from_string(value)


def text(slide, value, x, y, w, h, size=16, fill=INK, bold=False,
         font=FONT, align=PP_ALIGN.LEFT, valign=MSO_ANCHOR.TOP,
         margin=0.02, italic=False):
    shape = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    frame = shape.text_frame
    frame.clear()
    frame.word_wrap = True
    frame.margin_left = Inches(margin)
    frame.margin_right = Inches(margin)
    frame.margin_top = Inches(margin)
    frame.margin_bottom = Inches(margin)
    frame.vertical_anchor = valign
    for index, line in enumerate(value.split("\n")):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = align
        paragraph.space_after = Pt(2)
        run = paragraph.add_run()
        run.text = line
        run.font.name = font
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.italic = italic
        run.font.color.rgb = color(fill)
    return shape


def box(slide, x, y, w, h, fill, border=None, radius=False):
    kind = MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE
    shape = slide.shapes.add_shape(kind, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.fill.solid()
    shape.fill.fore_color.rgb = color(fill)
    shape.line.color.rgb = color(border or fill)
    if radius:
        shape.adjustments[0] = 0.08
    return shape


def circle(slide, x, y, d, fill, border=None):
    shape = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(x), Inches(y), Inches(d), Inches(d))
    shape.fill.solid()
    shape.fill.fore_color.rgb = color(fill)
    shape.line.color.rgb = color(border or fill)
    return shape


def connector(slide, x1, y1, x2, y2, stroke=LINE, width=1.5):
    shape = slide.shapes.add_connector(
        MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2)
    )
    shape.line.color.rgb = color(stroke)
    shape.line.width = Pt(width)
    return shape


def arrow(slide, x, y, w=0.28, h=0.22, fill=MINT):
    shape = slide.shapes.add_shape(MSO_SHAPE.CHEVRON, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.fill.solid()
    shape.fill.fore_color.rgb = color(fill)
    shape.line.color.rgb = color(fill)
    return shape


def card(slide, x, y, w, h, heading, body, accent=MINT, fill=WHITE,
         heading_size=16, body_size=12):
    box(slide, x, y, w, h, fill, border=LINE, radius=True)
    box(slide, x, y, 0.07, h, accent)
    text(slide, heading, x + 0.2, y + 0.16, w - 0.36, 0.34,
         size=heading_size, fill=INK, bold=True, font=DISPLAY)
    text(slide, body, x + 0.2, y + 0.58, w - 0.36, h - 0.68,
         size=body_size, fill=MUTED)


def base(prs, title, kicker, number, dark=False):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    bg = INK if dark else PAPER
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = color(bg)
    if dark:
        box(slide, 0.55, 0.55, 0.08, 0.36, MINT)
        text(slide, kicker.upper(), 0.78, 0.56, 6.5, 0.2, 9, MINT, True)
        text(slide, title, 0.72, 0.98, 11.8, 0.63, 27, WHITE, True, DISPLAY)
        foot = "CODEGRAPH  /  CODE UNDERSTANDING AGENT"
        foot_color = "AFC0BC"
        line_color = "355052"
    else:
        box(slide, 0.55, 0.43, 0.08, 0.28, CORAL)
        text(slide, kicker.upper(), 0.78, 0.45, 6.5, 0.2, 9, MUTED, True)
        text(slide, title, 0.72, 0.82, 11.8, 0.58, 26, INK, True, DISPLAY)
        foot = "CODEGRAPH  /  PROJECT OVERVIEW"
        foot_color = MUTED
        line_color = LINE
    connector(slide, 0.72, 7.04, 12.62, 7.04, line_color, 0.8)
    text(slide, foot, 0.72, 7.12, 8.0, 0.18, 8, foot_color, True)
    text(slide, f"{number:02d} / 10", 11.6, 7.11, 1.0, 0.2, 8, foot_color,
         True, align=PP_ALIGN.RIGHT)
    return slide


def make_deck():
    prs = Presentation()
    prs.slide_width = Inches(W)
    prs.slide_height = Inches(H)
    prs.core_properties.title = "CodeGraph & Code Understanding Agent"
    prs.core_properties.subject = "Project architecture, theory, workflows, and results"
    prs.core_properties.author = "Code Understanding Agent project"

    # 1. Cover
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = color(INK)
    box(slide, 0, 0, 0.14, H, MINT)
    text(slide, "PROJECT OVERVIEW  /  2026", 0.86, 0.82, 5.2, 0.3, 10, MINT, True)
    text(slide, "CodeGraph &\nCode Understanding Agent", 0.84, 1.55, 7.5, 1.8,
         34, WHITE, True, DISPLAY)
    text(slide, "From source code to a queryable map of software", 0.88, 3.62,
         6.7, 0.55, 18, "C4D4D0")
    box(slide, 0.88, 4.55, 1.1, 0.06, CORAL)
    text(slide, "ANALYZE  /  CONNECT  /  EXPLORE", 0.88, 4.84, 5.0, 0.25,
         10, "AFC0BC", True)
    # A restrained relationship motif doubles as a quiet graph illustration.
    points = [(9.3, 1.52, MINT), (11.3, 1.18, GOLD), (10.3, 2.62, CORAL),
              (12.0, 3.0, BLUE), (8.8, 3.65, GOLD), (10.8, 4.65, MINT),
              (12.1, 5.28, CORAL), (9.0, 5.55, BLUE)]
    links = [(0, 1), (0, 2), (0, 4), (1, 2), (1, 3), (2, 3), (2, 4),
             (2, 5), (3, 6), (4, 5), (4, 7), (5, 6), (5, 7)]
    for a, b in links:
        connector(slide, points[a][0] + 0.13, points[a][1] + 0.13,
                  points[b][0] + 0.13, points[b][1] + 0.13, "42605D", 1.2)
    for x, y, shade in points:
        circle(slide, x, y, 0.28, shade)
    text(slide, "Knowledge graph", 9.18, 6.08, 3.0, 0.24, 11, "C4D4D0", True,
         align=PP_ALIGN.CENTER)
    text(slide, "10-SLIDE PROJECT BRIEF", 0.88, 6.83, 4.0, 0.2, 8, "AFC0BC", True)
    text(slide, "01 / 10", 11.6, 6.83, 1.0, 0.2, 8, "AFC0BC", True,
         align=PP_ALIGN.RIGHT)

    # 2. Definitions and theory
    slide = base(prs, "The idea: represent code as a graph", "01  /  THEORY", 2)
    text(slide, "A code graph is a structured model of software entities and the relationships between them.",
         0.78, 1.58, 11.5, 0.55, 18, INK, True, DISPLAY)
    card(slide, 0.82, 2.48, 3.18, 1.45, "Node", "A file, class, function, or other symbol.", MINT, WHITE, 17, 13)
    card(slide, 0.82, 4.15, 3.18, 1.45, "Edge", "A typed link such as CALLS, IMPORTS, or INHERITS.", CORAL, WHITE, 17, 13)
    box(slide, 4.45, 2.18, 7.92, 3.78, INK, radius=True)
    text(slide, "GRAPH THINKING", 4.8, 2.52, 3.0, 0.25, 9, MINT, True)
    # Example graph: source layers and the dependency path between them.
    nodes = [(5.0, 3.55, "main.py", BLUE), (7.0, 3.55, "UserService", MINT),
             (9.1, 3.55, "UserRepository", GOLD), (11.15, 3.55, "User", CORAL)]
    for index in range(len(nodes) - 1):
        connector(slide, nodes[index][0] + 1.2, 4.0, nodes[index + 1][0], 4.0, "78918B", 1.7)
        arrow(slide, nodes[index + 1][0] - 0.22, 3.89, 0.23, 0.22, MINT)
    for x, y, label, shade in nodes:
        box(slide, x, y, 1.3, 0.82, "284245", border=shade, radius=True)
        text(slide, label, x + 0.08, y + 0.27, 1.14, 0.25, 11, WHITE, True,
             align=PP_ALIGN.CENTER)
    text(slide, "A graph lets us ask: what uses this? what does it depend on? how does a call path connect?",
         4.85, 5.05, 7.0, 0.55, 13, "C4D4D0")
    text(slide, "Call graph = a focused view of function-call relationships. Knowledge graph = broader code context.",
         0.82, 6.18, 11.3, 0.4, 11, MUTED, italic=True)

    # 3. Product scope / two pipelines
    slide = base(prs, "One project, two graph workflows", "02  /  SCOPE", 3)
    text(slide, "The repository combines fresh analysis with a separate bridge for an existing Graphify graph.",
         0.78, 1.52, 11.6, 0.4, 15, MUTED)
    box(slide, 0.82, 2.15, 5.55, 3.85, WHITE, border=LINE, radius=True)
    text(slide, "A  /  ANALYZE A REPOSITORY", 1.12, 2.45, 4.7, 0.28, 10, CORAL, True)
    text(slide, "CodeGraphContext MCP", 1.12, 2.95, 4.7, 0.48, 22, INK, True, DISPLAY)
    text(slide, "Local folder or GitHub URL\nIndex in a child MCP process\nExport graph, call graph, report, and manifest",
         1.14, 3.65, 4.62, 1.45, 14, MUTED)
    box(slide, 6.68, 2.15, 5.55, 3.85, WHITE, border=LINE, radius=True)
    text(slide, "B  /  EXPLORE A PREBUILT GRAPH", 6.98, 2.45, 4.8, 0.28, 10, MINT, True)
    text(slide, "Graphify query bridge", 6.98, 2.95, 4.7, 0.48, 22, INK, True, DISPLAY)
    text(slide, "Load graph.json into NetworkX when available\nQuery through CLI or HTTP JSON-RPC\nInspect the interactive graph view",
         7.0, 3.65, 4.7, 1.45, 14, MUTED)
    box(slide, 5.92, 3.7, 1.18, 0.76, INK, radius=True)
    text(slide, "TWO\nPATHS", 6.0, 3.83, 1.02, 0.49, 10, WHITE, True,
         align=PP_ALIGN.CENTER)
    text(slide, "They share the goal of code understanding, but use different sources and runtimes.",
         1.05, 6.28, 11.0, 0.36, 13, INK, True, align=PP_ALIGN.CENTER)

    # 4. Architecture
    slide = base(prs, "Architecture: analyzer and query bridge", "03  /  SYSTEM MAP", 4)
    text(slide, "Fresh analysis path", 0.82, 1.58, 3.0, 0.28, 11, CORAL, True)
    top = [(0.82, "Local / GitHub", "Repository source", BLUE),
           (3.13, "main.py", "Validate, clone, orchestrate", CORAL),
           (5.44, "MCP stdio", "Child CGC server", MINT),
           (7.75, "Graph index", "Temporary DB + job", GOLD),
           (10.06, "Artifacts", "HTML, JSON, report", BLUE)]
    for i, (x, heading, body, accent) in enumerate(top):
        card(slide, x, 2.0, 2.0, 1.17, heading, body, accent, WHITE, 13, 10)
        if i < len(top) - 1:
            arrow(slide, x + 2.05, 2.47, 0.2, 0.2, MUTED)
    text(slide, "Prebuilt Graphify path", 0.82, 3.8, 3.0, 0.28, 11, MINT, True)
    bottom = [(0.82, "graph.json", "Prebuilt nodes + links", GOLD),
              (3.13, "GraphLoader", "NetworkX or raw data", BLUE),
              (5.44, "QueryEngine", "Search + graph traversal", MINT),
              (7.75, "CLI / HTTP RPC", "Query interfaces", CORAL),
              (10.06, "Visualizer", "Interactive HTML", GOLD)]
    for i, (x, heading, body, accent) in enumerate(bottom):
        card(slide, x, 4.22, 2.0, 1.17, heading, body, accent, WHITE, 13, 10)
        if i < len(bottom) - 1:
            arrow(slide, x + 2.05, 4.69, 0.2, 0.2, MUTED)
    box(slide, 0.82, 5.85, 11.24, 0.58, PALE_GOLD, radius=True)
    text(slide, "Boundary to remember: the analyzer's CGC output is not the same datastore as the Graphify JSON bridge.",
         1.02, 6.02, 10.8, 0.24, 12, INK, True, align=PP_ALIGN.CENTER)

    # 5. Workflow / flowchart
    slide = base(prs, "Analysis workflow: source to deliverables", "04  /  FLOW", 5)
    text(slide, "The CLI owns the run; CodeGraphContext indexes through MCP over stdio.",
         0.82, 1.5, 11.4, 0.35, 14, MUTED)
    # Top row: input resolution
    box(slide, 0.85, 2.15, 2.4, 0.8, PALE_MINT, radius=True)
    text(slide, "Repository input", 1.02, 2.37, 2.06, 0.25, 14, INK, True, align=PP_ALIGN.CENTER)
    arrow(slide, 3.38, 2.43)
    box(slide, 3.83, 2.15, 2.55, 0.8, WHITE, border=LINE, radius=True)
    text(slide, "Validate path or URL", 4.0, 2.37, 2.2, 0.25, 13, INK, True, align=PP_ALIGN.CENTER)
    arrow(slide, 6.52, 2.43)
    box(slide, 6.98, 2.15, 2.3, 0.8, PALE_GOLD, radius=True)
    text(slide, "GitHub? shallow clone", 7.1, 2.37, 2.06, 0.25, 12, INK, True, align=PP_ALIGN.CENTER)
    arrow(slide, 9.43, 2.43)
    box(slide, 9.9, 2.15, 2.3, 0.8, PALE_CORAL, radius=True)
    text(slide, "Start child MCP", 10.03, 2.37, 2.04, 0.25, 13, INK, True, align=PP_ALIGN.CENTER)
    # Second row: indexing through outputs
    connector(slide, 11.05, 2.96, 11.05, 3.43, MUTED, 1.2)
    connector(slide, 11.05, 3.43, 1.95, 3.43, MUTED, 1.2)
    connector(slide, 1.95, 3.43, 1.95, 3.78, MUTED, 1.2)
    flow = [(0.85, "Index repository", "add_code_to_graph", MINT),
            (3.75, "Poll job status", "wait for completion", GOLD),
            (6.65, "Query relationships", "up to --max-edges", BLUE),
            (9.55, "Write deliverables", "graphs + report + manifest", CORAL)]
    for i, (x, heading, body, accent) in enumerate(flow):
        card(slide, x, 3.78, 2.48, 1.16, heading, body, accent, WHITE, 13, 10)
        if i < len(flow) - 1:
            arrow(slide, x + 2.57, 4.27, 0.22, 0.22, MUTED)
    box(slide, 0.86, 5.45, 5.15, 0.77, INK, radius=True)
    text(slide, "Isolated temporary database", 1.12, 5.62, 4.63, 0.25, 13, WHITE, True)
    text(slide, "Per-run DB is cleaned up after export; generated artifacts remain.",
         1.12, 5.92, 4.65, 0.18, 9, "C4D4D0")
    box(slide, 6.43, 5.45, 5.59, 0.77, PALE_MINT, radius=True)
    text(slide, "Optional: --visualize", 6.7, 5.62, 2.5, 0.25, 13, INK, True)
    text(slide, "Opens the generated local artifact index in a browser.",
         6.7, 5.92, 4.95, 0.18, 9, MUTED)

    # 6. Data model
    slide = base(prs, "The graph model: entities plus typed relationships", "05  /  DATA MODEL", 6)
    box(slide, 0.85, 1.72, 4.0, 4.65, INK, radius=True)
    text(slide, "NODE FAMILIES", 1.18, 2.03, 2.7, 0.25, 10, MINT, True)
    kinds = [("Repository / module", BLUE), ("File", MINT), ("Class", GOLD),
             ("Function", CORAL), ("Variable / symbol", "B89AD5")]
    for idx, (label, shade) in enumerate(kinds):
        y = 2.55 + idx * 0.62
        circle(slide, 1.2, y + 0.03, 0.22, shade)
        text(slide, label, 1.6, y, 2.7, 0.28, 13, WHITE, True)
    text(slide, "Properties can include file path, line, language, docstring, complexity, and resolution confidence.",
         1.18, 5.78, 3.23, 0.48, 10, "C4D4D0")
    box(slide, 5.25, 1.72, 7.18, 4.65, WHITE, border=LINE, radius=True)
    text(slide, "EXAMPLE DEPENDENCY PATH", 5.62, 2.03, 3.8, 0.25, 10, CORAL, True)
    path_nodes = [(5.72, "main.py", BLUE), (7.75, "UserService", MINT),
                  (9.8, "UserRepository", GOLD), (11.65, "User", CORAL)]
    for idx, (x, label, shade) in enumerate(path_nodes):
        box(slide, x, 3.13, 1.42, 0.78, PALE_MINT if idx % 2 == 0 else "EDF0E9",
            border=shade, radius=True)
        text(slide, label, x + 0.06, 3.38, 1.3, 0.25, 10, INK, True, align=PP_ALIGN.CENTER)
        if idx < len(path_nodes) - 1:
            connector(slide, x + 1.42, 3.52, path_nodes[idx + 1][0], 3.52, MUTED, 1.2)
            arrow(slide, path_nodes[idx + 1][0] - 0.2, 3.41, 0.2, 0.22, MINT)
    text(slide, "Relationships carry direction and type. A call graph filters to CALLS / HEURISTIC_CALLS.",
         5.65, 4.55, 6.3, 0.48, 13, INK, True)
    text(slide, "Graph exports preserve node labels, paths, relationship names, and selected properties; the visualizer redacts sensitive property names and common token formats.",
         5.65, 5.28, 6.15, 0.66, 11, MUTED)

    # 7. Query surface
    slide = base(prs, "Explore the graph through focused questions", "06  /  QUERY", 7)
    text(slide, "The QueryEngine turns graph traversal into nine practical operations.",
         0.82, 1.5, 11.2, 0.36, 14, MUTED)
    groups = [
        (0.85, "FIND", MINT, ["Search symbols", "List file symbols", "Get node details"]),
        (4.65, "TRACE", CORAL, ["Inspect dependencies", "Trace bounded BFS", "Read source lines"]),
        (8.45, "SUMMARIZE", GOLD, ["Browse communities", "Find high-degree hubs", "Get project summary"]),
    ]
    for x, heading, accent, entries in groups:
        box(slide, x, 2.05, 3.55, 3.75, WHITE, border=LINE, radius=True)
        box(slide, x, 2.05, 3.55, 0.62, accent, radius=True)
        text(slide, heading, x + 0.23, 2.24, 3.0, 0.22, 11, INK, True)
        for idx, item in enumerate(entries):
            y = 2.95 + idx * 0.76
            circle(slide, x + 0.24, y + 0.02, 0.2, accent)
            text(slide, item, x + 0.62, y, 2.62, 0.36, 13, INK, True)
    box(slide, 0.85, 6.08, 11.15, 0.48, INK, radius=True)
    text(slide, "Access: interactive CLI  |  HTTP JSON-RPC on /rpc  |  browser visualization on /visualize",
         1.03, 6.21, 10.8, 0.2, 11, WHITE, True, align=PP_ALIGN.CENTER)

    # 8. Deliverables
    slide = base(prs, "Deliverables designed for people and tools", "07  /  OUTPUTS", 8)
    text(slide, "Each run leaves a compact handoff package; the graph pages work as local, self-contained HTML.",
         0.82, 1.5, 11.4, 0.36, 14, MUTED)
    artifacts = [
        (0.85, 2.05, "knowledge_graph.html", "Explore file relationships", MINT),
        (4.68, 2.05, "call_graph.html", "Inspect call relationships", CORAL),
        (8.51, 2.05, "knowledge_graph.json", "Consume graph data", BLUE),
        (0.85, 3.72, "CGC_REPORT.md", "Review analysis findings", GOLD),
        (4.68, 3.72, "analysis_manifest.json", "Trace run inputs + status", MINT),
        (8.51, 3.72, "index.html", "Open the artifact hub", CORAL),
    ]
    for x, y, filename, desc, accent in artifacts:
        box(slide, x, y, 3.53, 1.28, WHITE, border=LINE, radius=True)
        box(slide, x + 0.2, y + 0.21, 0.48, 0.48, accent, radius=True)
        text(slide, "<>" if filename.endswith((".json", ".md")) else "G",
             x + 0.23, y + 0.34, 0.42, 0.2, 9, INK, True, align=PP_ALIGN.CENTER)
        text(slide, filename, x + 0.82, y + 0.2, 2.5, 0.3, 12, INK, True)
        text(slide, desc, x + 0.82, y + 0.63, 2.48, 0.34, 10, MUTED)
    box(slide, 0.85, 5.55, 11.19, 0.74, PALE_CORAL, radius=True)
    text(slide, "Visibility note", 1.08, 5.72, 1.6, 0.25, 12, INK, True)
    text(slide, "Exports are capped by --max-edges (default 2,000); manifest and graph JSON record truncation.",
         2.62, 5.72, 8.95, 0.28, 12, INK)

    # 9. Evidence-based sample
    slide = base(prs, "Sample analysis: a small graph with useful questions", "08  /  EVIDENCE", 9)
    text(slide, "The checked-in sample repository demonstrates layered Python code and two graph views.",
         0.82, 1.5, 11.4, 0.36, 14, MUTED)
    stats = [(0.85, "64", "Graphify nodes", MINT), (3.7, "82", "Graphify links", CORAL),
             (6.55, "203", "CGC relationships", GOLD), (9.4, "28", "Call relationships", BLUE)]
    for x, value, label, accent in stats:
        box(slide, x, 2.07, 2.55, 1.0, WHITE, border=LINE, radius=True)
        text(slide, value, x + 0.18, 2.2, 1.05, 0.42, 24, accent, True, DISPLAY)
        text(slide, label, x + 1.18, 2.32, 1.2, 0.3, 10, MUTED, True)
    box(slide, 0.85, 3.48, 6.25, 2.35, INK, radius=True)
    text(slide, "SAMPLE DEPENDENCY STORY", 1.15, 3.77, 3.6, 0.22, 9, MINT, True)
    text(slide, "main.py", 1.18, 4.48, 1.0, 0.25, 13, WHITE, True)
    arrow(slide, 2.2, 4.49, fill=MINT)
    text(slide, "UserService", 2.57, 4.48, 1.28, 0.25, 13, WHITE, True)
    arrow(slide, 3.92, 4.49, fill=MINT)
    text(slide, "UserRepository", 4.29, 4.48, 1.58, 0.25, 12, WHITE, True)
    arrow(slide, 5.87, 4.49, fill=MINT)
    text(slide, "User", 6.15, 4.48, 0.66, 0.25, 13, WHITE, True)
    text(slide, "One reported hub: Calculator.add (in-degree 3). Zero-caller entries are candidates, not proof of dead code.",
         1.18, 5.15, 5.55, 0.45, 10, "C4D4D0")
    card(slide, 7.48, 3.48, 4.5, 2.35, "Interpret with care",
         "Graph edges may be heuristic. Export caps can omit links. Use report findings to guide review, then confirm in source and tests.",
         CORAL, WHITE, 16, 12)
    text(slide, "Graphify example: 64 nodes / 82 links. Latest checked-in CGC manifest: 203 total / 28 call edges (edge limit 300).",
         0.9, 6.15, 11.1, 0.35, 10, MUTED, italic=True, align=PP_ALIGN.CENTER)

    # 10. Run, verify, and next steps
    slide = base(prs, "Run it, verify it, improve it", "09  /  OPERATIONS", 10)
    box(slide, 0.85, 1.65, 6.15, 4.82, INK, radius=True)
    text(slide, "QUICK START", 1.18, 1.98, 2.0, 0.25, 10, MINT, True)
    commands = [
        ("Analyze + open outputs", "python main.py ../sample-python-repository --visualize"),
        ("Query the prebuilt graph", "python -m src.cli"),
        ("Serve query + visualization", "python -m src.server"),
        ("Windows backend checks", ".\\scripts\\codegraph.ps1 doctor"),
    ]
    for idx, (label, command) in enumerate(commands):
        y = 2.47 + idx * 0.83
        text(slide, label, 1.2, y, 5.2, 0.22, 11, "C4D4D0", True)
        text(slide, command, 1.2, y + 0.27, 5.35, 0.3, 10, WHITE, font="Consolas")
    box(slide, 7.48, 1.65, 4.52, 2.06, WHITE, border=LINE, radius=True)
    text(slide, "QUALITY CHECK", 7.78, 1.98, 2.0, 0.24, 10, CORAL, True)
    text(slide, "15 query-engine tests pass. Analyzer tests are currently blocked in this environment because `mcp` is missing.",
         7.78, 2.43, 3.85, 0.88, 13, INK, True)
    box(slide, 7.48, 4.02, 4.52, 2.45, PALE_GOLD, radius=True)
    text(slide, "NEXT IMPROVEMENTS", 7.78, 4.32, 2.5, 0.24, 10, INK, True)
    text(slide, "1  Install project requirements in the active environment\n2  Add integration coverage for MCP indexing\n3  Validate report metrics and heuristic findings\n4  Surface truncation and backend prerequisites in the UI",
         7.78, 4.77, 3.83, 1.25, 12, INK)

    prs.save(OUT)
    print(f"Created {OUT} ({len(prs.slides)} slides)")


if __name__ == "__main__":
    make_deck()
"""Tool names shared by the standalone MCP server and the browser."""

ARTIFACT_TOOLS = (
    'save_html', 'save_landing', 'get_landing', 'html_to_pdf',
    'save_presentation', 'get_presentation', 'list_images', 'read_template',
    'list_templates', 'list_artifacts',
)

BROWSER_TOOLS = tuple(name for name in ARTIFACT_TOOLS if name not in ('save_html', 'html_to_pdf'))

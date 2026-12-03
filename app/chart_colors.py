"""Shared chart colors for review status and the full project catalog."""

from colorsys import hls_to_rgb

REVIEW_COLORS = {
    "Đã xác nhận": "#15803D",
    "Chờ duyệt": "#F59E0B",
    "Đã từ chối": "#DC2626",
}

PROJECT_PALETTE = (
    "#2563EB", "#7C3AED", "#0D9488", "#EA580C", "#DB2777",
    "#4D7C0F", "#A16207", "#0369A1", "#A21CAF", "#475569",
)
UNASSIGNED_COLOR = "#64748B"


def project_colors(projects: dict) -> dict:
    colors = {}
    for index, project_id in enumerate(sorted(projects)):
        if index < len(PROJECT_PALETTE):
            colors[project_id] = PROJECT_PALETTE[index]
        else:
            hue = (index * 0.61803398875) % 1
            rgb = hls_to_rgb(hue, 0.39 if index % 2 else 0.49, 0.68)
            colors[project_id] = "#" + "".join(f"{round(channel * 255):02X}" for channel in rgb)
    return colors


def project_label_colors(values: list[tuple[str, int]], projects: dict, rows=None) -> dict:
    """Map catalog labels and unique report aliases to the same project color."""
    assigned = project_colors(projects)
    catalog_ids = {label: project_id for project_id, label in projects.items()}
    report_ids = {}
    for row in rows or ():
        if row.get("du_an") and row.get("_project_id") in assigned:
            report_ids.setdefault(row["du_an"], set()).add(row["_project_id"])
    result = {}
    for label, _ in values:
        aliases = report_ids.get(label, set())
        project_id = catalog_ids.get(label) if label in catalog_ids else (
            next(iter(aliases)) if len(aliases) == 1 else None)
        result[label] = assigned.get(project_id, UNASSIGNED_COLOR)
    return result


def color_scale(values: list[tuple[str, int]], colors: dict[str, str]) -> dict:
    labels = [label for label, _ in values]
    return {"domain": labels, "range": [colors.get(label, UNASSIGNED_COLOR) for label in labels]}

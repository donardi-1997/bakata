"""Render a weekly market run as a Spanish Markdown decision report.

Answers, per candidate and only from recorded evidence: what to sell, at what
price, margin, demand proxy, competition, advertising ceiling and risks.
Every unknown is printed as unknown together with the missing input.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

UNKNOWN = "desconocido"


def cop(minor):
    return UNKNOWN if minor is None else "$" + f"{minor / 100:,.0f}".replace(",", ".")


STATUS = {
    "evaluable": (0, "evaluable: margen positivo a precio de mercado"),
    "needs_costs": (1, "falta costo de proveedor y envío para decidir"),
    "weak_evidence": (2, "evidencia de mercado débil (1 listado): falta costo y más fuentes"),
    "no_price": (3, "coincidencias sin precio publicado o agotadas"),
    "no_evidence": (3, "sin evidencia de mercado en fuentes permitidas"),
    "negative_margin": (4, "descartar o renegociar: margen negativo a precio de mercado"),
}


def status_code(c: dict) -> str:
    """Rank by evidence completeness, never by invented profitability."""
    econ = c["economics"]
    if econ["scenarios"]:
        return "evaluable" if econ["scenarios"]["median"]["contribution_minor"] > 0 else "negative_margin"
    if econ["market"]:
        return "needs_costs" if c["matched"] >= 2 else "weak_evidence"
    return "no_price" if c["matched"] else "no_evidence"


def _status(c: dict) -> tuple[int, str]:
    return STATUS[status_code(c)]


def risks(c: dict) -> list[str]:
    out = []
    market = c["economics"]["market"]
    if c["competition"] == "alta":
        out.append("competencia alta en fuentes observadas")
    if market and market["n"] >= 2 and market["max"] > 2 * market["min"]:
        out.append("dispersión de precios >2x: probablemente variantes o kits distintos; revisar coincidencias")
    if c["matched"] and not c["confirmed"]:
        out.append("coincidencias solo probables (sin GTIN): requieren revisión humana")
    if any(l["price_change_pct"] for l in c["listings"]):
        out.append("cambios de precio desde la ejecución anterior")
    if not c["matched"]:
        out.append("sin precio de referencia: no fijar precio a ciegas")
    return out


def render(report: dict) -> str:
    rows = sorted(report["candidates"], key=lambda c: (_status(c)[0], -c["matched"], c["id"]))
    with_market = sum(1 for c in rows if c["economics"]["market"])
    with_costs = sum(1 for c in rows if not c["economics"]["missing_inputs"])
    lines = [f"# Informe de mercado — ejecución {report['run_id']} ({report['generated_at']})", "",
             f"Fuentes consultadas: {', '.join(report['sources'])}. Candidatos: {len(rows)}; "
             f"con precio de mercado: {with_market}; con costos revisados: {with_costs}.", "",
             "Reglas: solo listados públicos permitidos por robots.txt; coincidencias **probables** no son equivalencias "
             "confirmadas; margen, CPA y ROAS solo se calculan con costo de proveedor y envío reales.", "",
             "## Respuestas de la semana", "",
             "| Candidato | Estado | Precio de mercado (mín · mediana · máx) | Competencia | Margen a mediana | CPA máx. | ROAS equilibrio |",
             "|---|---|---|---|---|---|---|"]
    for c in rows:
        econ, market = c["economics"], c["economics"]["market"]
        price = f"{cop(market['min'])} · {cop(market['median'])} · {cop(market['max'])} (n={market['n']})" if market else UNKNOWN
        median = (econ["scenarios"] or {}).get("median")
        lines.append(f"| {c['id']} {c['name']} | {_status(c)[1]} | {price} | {c['competition']} ({c['matched']} listados, "
                     f"{c['sources_with_match']} fuentes) | {str(median['margin_pct']) + '%' if median else UNKNOWN} | "
                     f"{cop(median['max_cpa_minor']) if median else UNKNOWN} | "
                     f"{median['breakeven_roas'] if median and median['breakeven_roas'] else UNKNOWN} |")
    lines += ["", "## Detalle por candidato con evidencia", ""]
    for c in rows:
        if not c["matched"]:
            continue
        econ = c["economics"]
        lines += [f"### {c['id']} — {c['name']}", "",
                  f"- Búsqueda: `{c['query']}`. Coincidencias: {c['matched']} ({c['confirmed']} confirmadas por GTIN); "
                  f"similares rechazadas: {c['rejected_similar']}.",
                  f"- Precio competitivo (mediana): {cop(econ['competitive_price_minor'])}. "
                  f"Precio mínimo viable: {cop(econ['min_viable_price_minor'])}"
                  + (f" (falta: {', '.join(econ['missing_inputs'])})" if econ["missing_inputs"] else "") + ".",
                  "- Demanda: no hay ventas públicas en estas fuentes; la presencia en tiendas es solo un indicio, no demanda medida.",
                  f"- Riesgos: {'; '.join(risks(c)) or 'ninguno detectado con la evidencia disponible'}.", "",
                  "| Fuente | Estado | Precio | Disponible | Vendedor | Título |", "|---|---|---|---|---|---|"]
        for l in sorted(c["listings"], key=lambda l: l["price_minor"] or 0)[:8]:
            change = f" ({l['price_change_pct']:+}%)" if l["price_change_pct"] else ""
            available = {True: "sí", False: "no", None: UNKNOWN}[l["available"]]
            lines.append(f"| {l['source']} | {l['state']} | {cop(l['price_minor'])}{change} | {available} | "
                         f"{(l['seller'] or UNKNOWN)[:30]} | [{l['title'][:60]}]({l['url']}) |")
        lines.append("")
    lines += ["## Fuentes no utilizadas", ""]
    lines += [f"- **{s['source']}** ({s['status']}): {s['reason']}" for s in report["blocked_sources"]]
    return "\n".join(lines) + "\n"


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    args.out.write_text(render(json.loads(args.report.read_text(encoding="utf-8"))), encoding="utf-8")


if __name__ == "__main__":
    main()

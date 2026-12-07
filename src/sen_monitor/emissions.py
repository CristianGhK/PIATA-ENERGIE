"""Motor de calcul emisii CO2 echivalent (Direct Scope 2/ANRE + Lifecycle IPCC LCA),
intensitate pe consum (ajustata cu importurile), Factor de Emisie Marginal (MEF)
si estimarea componentei EU ETS in pretul PZU.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .config import load_emission_factors


SOURCE_KEYS = (
    "carbune",
    "hidrocarburi",
    "nuclear",
    "hidro",
    "eolian",
    "fotovoltaic",
    "biomasa",
    "stocare",
    "altele",
)


@dataclass
class EmissionsResult:
    # Emisii specifice pe PRODUCTIE interna (g CO2e / kWh == kg CO2e / MWh)
    co2_direct_prod_g_kwh: float | None
    co2_lca_prod_g_kwh: float | None
    # Emisii specifice pe CONSUM (ajustate cu importurile nete daca SEN importa)
    co2_direct_cons_g_kwh: float | None
    co2_lca_cons_g_kwh: float | None
    # Emisii totale orare (tone CO2e / ora)
    co2_direct_total_t_h: float | None
    co2_lca_total_t_h: float | None
    # Procent regenerabile si energie fara emisii (low-carbon = RES + Nuclear)
    res_share_pct: float | None
    low_carbon_share_pct: float | None
    fossil_share_pct: float | None
    # Factor de emisie marginal estimat (MEF) si tehnologia marginala probabila
    marginal_tech: str | None
    mef_direct_g_kwh: float | None
    mef_lca_g_kwh: float | None
    # Componenta estimata EU ETS in pretul marginal si mediu (EUR / MWh)
    ets_cost_avg_eur_mwh: float | None
    ets_cost_marginal_eur_mwh: float | None


def _pos(val: float | None) -> float:
    if val is None:
        return 0.0
    try:
        v = float(val)
    except (TypeError, ValueError):
        return 0.0
    return v if v > 0 else 0.0


def _weighted_import_intensity(
    cross_border: dict[str, float | None] | None,
    factors: dict[str, Any],
    mode: str,
) -> float:
    """Calculeaza intensitatea CO2 a importurilor ponderata cu fluxurile fizice de intrare.

    Conventie: in `cross_border`, valorile pozitive (+) = IMPORT in Romania, negative (-) = EXPORT.
    Daca nu avem defalcare pe granite, folosim `import_default`.
    """
    default_key = "direct_scope2_g_per_kwh" if mode == "direct" else "lifecycle_lca_g_per_kwh"
    default_val = float(factors[default_key]["import_default"])

    if not cross_border:
        return default_val

    neighbors = factors.get("neighbor_intensity_g_per_kwh", {})
    total_imp_mw = 0.0
    weighted_co2 = 0.0
    for code, flow_mw in cross_border.items():
        if flow_mw is not None and flow_mw > 0:
            code_u = code.upper()
            if code_u in neighbors:
                intensity = float(neighbors[code_u][mode])
            else:
                intensity = default_val
            total_imp_mw += flow_mw
            weighted_co2 += flow_mw * intensity

    if total_imp_mw <= 0:
        return default_val
    return weighted_co2 / total_imp_mw


def estimate_marginal_technology(
    mix: dict[str, float | None],
    sold_mw: float | None,
    price_eur_mwh: float | None,
    factors: dict[str, Any],
) -> tuple[str, float, float]:
    """Estimeaza tehnologia marginala (care seteaza pretul si MEF) la o ora data.

    Heuristica merit-order specifica SEN Romania + cuplare SDAC:
    - Pret <= 5 EUR/MWh: Regenerabile / Nuclear (surplus, curtailment)
    - Pret <= 35 EUR/MWh si hidro mare (> 25% din productie): Hidro / Regenerabile
    - Import net semnificativ (> 400 MW) si pret ridicat: Import regional (sau Gaz/Carbune)
    - Carbune activ semnificativ (> 350 MW) si pret > 95 EUR/MWh (sau sarcina mare): Carbune / Lignit
    - Hidrocarburi active (> 250 MW): Gaz natural (CCGT/CET) — cel mai frecvent generator marginal in RO
    - Fallback: Hidro dispecerizabil
    """
    direct = factors["direct_scope2_g_per_kwh"]
    lca = factors["lifecycle_lca_g_per_kwh"]

    carbune = _pos(mix.get("carbune"))
    gaz = _pos(mix.get("hidrocarburi"))
    hidro = _pos(mix.get("hidro"))
    res = _pos(mix.get("eolian")) + _pos(mix.get("fotovoltaic")) + hidro + _pos(mix.get("biomasa"))
    total_prod = sum(_pos(mix.get(k)) for k in SOURCE_KEYS)

    # 1. Pret negativ sau aproape zero -> surplus regenerabile / nuclear
    if price_eur_mwh is not None and price_eur_mwh <= 5.0:
        return ("Regenerabile (surplus)", 0.0, 25.0)

    # 2. Pret foarte mic -> hidro / RES la margine
    if price_eur_mwh is not None and price_eur_mwh <= 35.0 and total_prod > 0 and (res / total_prod) >= 0.55:
        return ("Hidro / Regenerabile", 0.0, 24.0)

    # 3. Carbune (lignit) la margine cand pretul e ridicat si carbunele ruleaza semnificativ
    if carbune >= 350.0 and (price_eur_mwh is None or price_eur_mwh >= 105.0):
        # Daca si gazul e foarte mare si pretul e moderat-mare, gazul e de obicei mai flexibil,
        # dar in varfuri de pret (>130 EUR) sau cand carbune > gaz -> carbunele seteaza marginea
        if (price_eur_mwh is not None and price_eur_mwh >= 130.0) or carbune >= gaz:
            return ("Carbune (Lignit/Huila)", float(direct["carbune"]), float(lca["carbune"]))

    # 4. Import net puternic la ore de varf -> import regional la margine
    if sold_mw is not None and sold_mw > 500.0 and (price_eur_mwh is not None and price_eur_mwh >= 90.0):
        # Mixul marginal de import in Europa Centrala/SE este de obicei gaz/carbune regional
        return ("Import regional (cuplare)", float(direct["import_default"]), float(lca["import_default"]))

    # 5. Gaz natural (hidrocarburi) - generatorul marginal flexibil standard in SEN
    if gaz >= 200.0:
        return ("Hidrocarburi (Gaz natural)", float(direct["hidrocarburi"]), float(lca["hidrocarburi"]))

    # 6. Carbune daca gazul e foarte jos
    if carbune >= 150.0:
        return ("Carbune (Lignit/Huila)", float(direct["carbune"]), float(lca["carbune"]))

    # 7. Hidro dispecerizabil
    if hidro > 0:
        return ("Hidro dispecerizabil", float(direct["hidro"]), float(lca["hidro"]))

    return ("Mix rezidual", float(direct["altele"]), float(lca["altele"]))


def calculate_emissions(
    mix: dict[str, float | None],
    consum_mw: float | None = None,
    sold_mw: float | None = None,
    price_eur_mwh: float | None = None,
    cross_border: dict[str, float | None] | None = None,
    eua_price_eur_t: float | None = None,
    factors: dict[str, Any] | None = None,
) -> EmissionsResult:
    """Calculeaza toti indicatorii de emisii CO2e si EU ETS pentru o ora.

    Conventie `sold_mw`:
      - `sold_mw > 0` => IMPORT NET (Consum > Productie) — conventia standard Transelectrica!
      - `sold_mw < 0` => EXPORT NET (Productie > Consum)
    Notă: g CO2e / kWh este numeric egal cu kg CO2e / MWh.
    """
    if factors is None:
        factors = load_emission_factors()

    direct_map = factors["direct_scope2_g_per_kwh"]
    lca_map = factors["lifecycle_lca_g_per_kwh"]
    eua_price = float(eua_price_eur_t) if eua_price_eur_t is not None else float(
        factors.get("eu_ets", {}).get("default_eua_price_eur_t", 72.0)
    )

    # Productie pozitiva pe surse (stocarea negativa = incarcare, nu generare)
    pos_mix = {k: _pos(mix.get(k)) for k in SOURCE_KEYS}
    total_prod_mw = sum(pos_mix.values())

    if total_prod_mw <= 0:
        return EmissionsResult(
            co2_direct_prod_g_kwh=None,
            co2_lca_prod_g_kwh=None,
            co2_direct_cons_g_kwh=None,
            co2_lca_cons_g_kwh=None,
            co2_direct_total_t_h=None,
            co2_lca_total_t_h=None,
            res_share_pct=None,
            low_carbon_share_pct=None,
            fossil_share_pct=None,
            marginal_tech=None,
            mef_direct_g_kwh=None,
            mef_lca_g_kwh=None,
            ets_cost_avg_eur_mwh=None,
            ets_cost_marginal_eur_mwh=None,
        )

    # Emisii totale productie (in kg CO2e / h = MW * g/kWh; impartim la 1000 pentru tone/h)
    # Daca avem lignit si huila separate in mix, le folosim precis
    lignit_mw = _pos(mix.get("lignit"))
    huila_mw = _pos(mix.get("huila"))

    direct_kg_h = 0.0
    lca_kg_h = 0.0

    for k, mw in pos_mix.items():
        if mw <= 0:
            continue
        if k == "carbune" and (lignit_mw > 0 or huila_mw > 0):
            # Folosim defalcarea precisa lignit vs huila daca e disponibila
            split_sum = lignit_mw + huila_mw
            scale = mw / split_sum if split_sum > 0 else 1.0
            direct_kg_h += (lignit_mw * scale * float(direct_map["lignit"])) + (
                huila_mw * scale * float(direct_map["huila"])
            )
            lca_kg_h += (lignit_mw * scale * float(lca_map["lignit"])) + (
                huila_mw * scale * float(lca_map["huila"])
            )
        else:
            direct_kg_h += mw * float(direct_map.get(k, direct_map["altele"]))
            lca_kg_h += mw * float(lca_map.get(k, lca_map["altele"]))

    co2_direct_prod = direct_kg_h / total_prod_mw
    co2_lca_prod = lca_kg_h / total_prod_mw

    # Emisii pe CONSUM (daca importam net, adaugam intensitatea importului ponderata)
    # Daca exportam net (sold <= 0), intensitatea consumului = intensitatea productiei interne
    eff_sold = sold_mw
    if eff_sold is None and consum_mw is not None:
        eff_sold = consum_mw - total_prod_mw

    if eff_sold is not None and eff_sold > 0:
        imp_direct = _weighted_import_intensity(cross_border, factors, "direct")
        imp_lca = _weighted_import_intensity(cross_border, factors, "lca")
        denom = total_prod_mw + eff_sold
        co2_direct_cons = (direct_kg_h + eff_sold * imp_direct) / denom
        co2_lca_cons = (lca_kg_h + eff_sold * imp_lca) / denom
    else:
        co2_direct_cons = co2_direct_prod
        co2_lca_cons = co2_lca_prod

    # Ponderea categoriilor in productia interna
    res_mw = pos_mix["hidro"] + pos_mix["eolian"] + pos_mix["fotovoltaic"] + pos_mix["biomasa"]
    low_carbon_mw = res_mw + pos_mix["nuclear"]
    fossil_mw = pos_mix["carbune"] + pos_mix["hidrocarburi"]

    res_share = (res_mw / total_prod_mw) * 100.0
    low_carbon_share = (low_carbon_mw / total_prod_mw) * 100.0
    fossil_share = (fossil_mw / total_prod_mw) * 100.0

    # Tehnologie marginala & MEF
    marginal_tech, mef_direct, mef_lca = estimate_marginal_technology(
        mix=mix,
        sold_mw=eff_sold,
        price_eur_mwh=price_eur_mwh,
        factors=factors,
    )

    # Cost EU ETS: (g/kWh == kg/MWh) / 1000 = tCO2/MWh * EUR/tCO2
    ets_avg = (co2_direct_prod / 1000.0) * eua_price
    ets_marginal = (mef_direct / 1000.0) * eua_price

    return EmissionsResult(
        co2_direct_prod_g_kwh=round(co2_direct_prod, 2),
        co2_lca_prod_g_kwh=round(co2_lca_prod, 2),
        co2_direct_cons_g_kwh=round(co2_direct_cons, 2),
        co2_lca_cons_g_kwh=round(co2_lca_cons, 2),
        co2_direct_total_t_h=round(direct_kg_h / 1000.0, 2),
        co2_lca_total_t_h=round(lca_kg_h / 1000.0, 2),
        res_share_pct=round(res_share, 2),
        low_carbon_share_pct=round(low_carbon_share, 2),
        fossil_share_pct=round(fossil_share, 2),
        marginal_tech=marginal_tech,
        mef_direct_g_kwh=round(mef_direct, 2),
        mef_lca_g_kwh=round(mef_lca, 2),
        ets_cost_avg_eur_mwh=round(ets_avg, 2),
        ets_cost_marginal_eur_mwh=round(ets_marginal, 2),
    )

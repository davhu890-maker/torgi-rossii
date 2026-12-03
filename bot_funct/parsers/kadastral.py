import logging
from typing import Optional
logger = logging.getLogger(__name__)

def kadastral_estimate(lot: dict) -> Optional[float]:
    try:
        cenak = float(str(lot.get('Ценакад') or '0').replace(' ', ''))
        area = float(str(lot.get('Площ') or '0').replace(',', '.'))
        if cenak <= 0 or area <= 0:
            return None
        cad_m2 = cenak / area
        k = 1.25
        try:
            floor = int(lot.get('Этаж') or 0)
            floors = int(lot.get('Этажей') or 0)
            if floor == 1:
                k *= 0.93
            elif floors and floor == floors:
                k *= 0.95
            elif floor >= 5:
                k *= 1.02
        except (ValueError, TypeError):
            pass
        if area < 32:
            k *= 1.08
        elif area > 80:
            k *= 0.95
        result = cad_m2 * k
        logger.info('Кадастровый: кад.стоим.=%.0f ₽, площ=%.1fм², кад/м²=%.0f ₽, k=%.3f → %.0f ₽/м² → оценка %s ₽', cenak, area, cad_m2, k, result, f'{result * area:,.0f}'.replace(',', ' '))
        return result
    except (ValueError, TypeError):
        return None


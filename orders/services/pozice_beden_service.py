from ..choices import StavBednyChoice
from ..models import Bedna


def get_bedny_podle_pozice(kody_pozic='ABCDEFGHIJ', *, zahrnout_k_navezeni=False):
    """Vrátí čísla a stavy beden pro zadané sloupce mřížky."""
    bedny_podle_pozice = {kod: [] for kod in kody_pozic}
    stavy = [StavBednyChoice.NAVEZENO]
    if zahrnout_k_navezeni:
        stavy.append(StavBednyChoice.K_NAVEZENI)

    bedny = (
        Bedna.objects.filter(
            stav_bedny__in=stavy,
            pozice__kod__in=bedny_podle_pozice,
        )
        .order_by('pozice__kod', 'cislo_bedny')
        .values_list('pozice__kod', 'cislo_bedny', 'stav_bedny')
    )
    for kod, cislo_bedny, stav in bedny:
        bedny_podle_pozice[kod].append({
            'cislo': cislo_bedny,
            'k_navezeni': stav == StavBednyChoice.K_NAVEZENI,
        })
    return bedny_podle_pozice

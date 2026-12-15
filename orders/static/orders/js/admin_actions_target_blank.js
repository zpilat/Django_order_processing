document.addEventListener('DOMContentLoaded', function () {
    // Seznam akcí, které se mají otevírat v novém panelu
    const actionsTargetBlank = [
        'tisk_karet_beden_action',
        'tisk_karet_beden_zakazek_action',
        'tisk_karet_beden_kamionu_action',
        'tisk_karet_bedny_a_kontroly_action',
        'tisk_dodaciho_listu_kamionu_action',
        'vytisknout_dodaci_list',
        'vytisknout_objednavku',
        'tisk_proforma_faktury_kamionu_action',
        'tisk_karet_kontroly_kvality_action',
        'tisk_vyplnenych_karet_kontroly_kvality_action',
        'tisk_karet_kontroly_kvality_zakazek_action',
        'tisk_karet_kontroly_kvality_kamionu_action',
        'tisk_vyplnenych_karet_kontroly_kvality_kamionu_vydej_action',
        'tisk_karet_bedny_a_kontroly_kamionu_action',
        'tisk_protokolu_kamionu_vydej_action',
        'tisk_vazniho_seznamu_kamionu_action',
        'oznacit_rovna_se_action',
        'tisk_pruvodky_vruty_sarze_action',
        'tisk_rozpracovanost_action',
        'tisk_prehledu_zakazek_kamionu_action',
        'tisk_karty_kontroly_prohybu_kamionu_action',
        'odeslat_na_zinkovani_action',
    ];

    // Najdi hlavní formulář v adminu podle id (nejbezpečnější)
    const actionForm = document.getElementById('changelist-form');
    if (!actionForm) return;

    actionForm.addEventListener('submit', function(event) {
        const submitter = (event && event.submitter) || document.activeElement;
        const submitterName = submitter && submitter.name ? submitter.name : '';

        // Apply target logic only for admin actions ("Provést" button).
        // For list-editable save and other submits, always submit in current tab.
        if (submitterName !== 'index') {
            actionForm.removeAttribute('target');
            return;
        }

        const actionSelects = actionForm.querySelectorAll('select[name="action"]');
        if (!actionSelects.length) return;

        let selectedAction = '';
        actionSelects.forEach(select => {
            if (select && select.value && select.value !== '__model__' && select.value !== '') {
                selectedAction = select.value;
            }
        });

        let explicitTarget = null;
        if (selectedAction === 'oznacit_rovna_se_action') {
            try {
                const windowName = 'bedna_rovnani_print';
                window.open('', windowName);
                explicitTarget = windowName;
            } catch (err) {
                explicitTarget = null;
            }
        }

        if (actionsTargetBlank.includes(selectedAction)) {
            actionForm.setAttribute('target', explicitTarget || '_blank');
        } else {
            actionForm.removeAttribute('target');
        }

        if (selectedAction === 'oznacit_rovna_se_action' || selectedAction === 'odeslat_na_zinkovani_action') {
            setTimeout(function () {
                try {
                    if (window.sessionStorage) {
                        window.sessionStorage.removeItem('model-reload-after-action');
                    }
                } catch (err) {
                    /* ignore storage errors */
                }
                window.location.reload();
            }, 1000);
        }
    });
});

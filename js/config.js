// Anzeigetexte und Farben des Explorers. Alle Formulierungen der Projektkarte stehen hier,
// damit sie ohne Code-Änderung angepasst werden können.

(function () {
  'use strict';

  window.EXPLORER_CONFIG = {
    // Missionen — Bezeichnungen und Farben wie in der Präsentation
    missions: {
      climate: { label: 'Klimawandel meistern',         color: '#d34a56', icon: 'Climate' },
      cities:  { label: 'Klimaneutrale Stadt',          color: '#76a772', icon: 'Cities' },
      cancer:  { label: 'Krebs besiegen',               color: '#d39c45', icon: 'Cancer' },
      soil:    { label: 'Gesunde Böden',                color: '#7d5e9c', icon: 'Soil' },
      water:   { label: 'Wasser und Gewässer schützen', color: '#6a8cb7', icon: 'Waters' },
    },

    // Reihenfolge = Reihenfolge der Schaltflächen im Quellen-Filter
    sources: {
      eu_fp:     'EU-Rahmenprogramm',
      ffg:       'FFG',
      fwf:       'FWF',
      life:      'LIFE',
      wwtf:      'WWTF',
      nzrl:      'Netzwerk Zukunftsraum Land',
      innovfund: 'EU-Innovationsfonds',
      other:     'Sonstige',
    },

    // Kurzform für die Schaltflächen des Quellen-Filters (sonst wie oben)
    sourceButtons: {
      eu_fp:     'EU',
      nzrl:      'ZRL',
      innovfund: 'Innovationsfonds',
    },

    linkLabels: {
      eu_fp:     'Projektseite bei CORDIS',
      ffg:       'Projektseite bei der FFG',
      fwf:       'Projektseite beim FWF',
      life:      'Projektseite in der LIFE-Datenbank',
      wwtf:      'Projektseite beim WWTF',
      nzrl:      'Projektseite bei Zukunftsraum Land',
      innovfund: 'Projektseite bei der EU',
      other:     'Projektseite',
    },

    // Betrag auf Projektebene — die Beschriftung sagt, was er umfasst (budget_kind aus dem Export)
    budgetLabels: {
      eu_funding_to_austrian_participants: 'EU-Förderung österr. Beteiligte',
      eu_funding_to_all_participants:      'EU-Förderung (alle Beteiligten)',
      fwf_funding:                         'FWF-Förderung',
      wwtf_funding_awarded:                'WWTF-Förderung',
      cap_public_funding:                  'Öffentliche Mittel (GAP)',
    },

    // Rolle einer Beteiligung (null = in der Quelle nicht angegeben)
    roles: {
      coordinator:          'Koordination',
      sole_applicant:       'Einzelantragsteller',
      participant:          'Partner',
      partner:              'Partner',
      thirdParty:           'Verbundener Dritter',
      associatedPartner:    'Assoziierter Partner',
      internationalPartner: 'Internationaler Partner',
      null:                 'Rolle nicht angegeben',
    },

    // Förderstatus — "amount" zeigt den Betrag selbst
    funding: {
      no_eu_funding: 'ohne EU-Förderung',
      third_party:   'Förderung über Partner',
      not_public:    'Förderung nicht öffentlich',
      in_kind:       'In-kind',
      unknown:       'Förderung nicht bekannt',
      project_level: '',   // Betrag steht beim Projekt, nicht je Organisation
    },

    notes: {
      partnersIncomplete: 'Weitere Partner sind in dieser Quelle nicht erfasst.',
      notInCordis:        'in CORDIS nicht gelistet',
      ended:              'ausgeschieden',
      noLocation:         'Standort nicht veröffentlicht',
      noDot:              'kein Punkt auf der Karte',
      abstractEnglish:    'Kurzbeschreibung auf Englisch, wie von der Förderstelle veröffentlicht',
    },

    // CORDIS verwendet zwei Ländercodes, die nicht ISO 3166 entsprechen
    countryCodeFixes: { UK: 'GB', EL: 'GR' },
  };
})();

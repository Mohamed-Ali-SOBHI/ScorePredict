# Remplacement d'Understat pendant sa maintenance

Depuis début novembre 2026, Understat répond par une page de maintenance. Le module
`data_pipeline/understat_mirror.py` renvoie le même format de données et prend le relais
automatiquement. **Dès qu'Understat répond, il redevient la source** : aucun réglage à faire.

## D'où viennent les chiffres

- Jusqu'au 1er novembre 2026 : valeurs Understat d'origine (`understat_mirror/archive_2026.json.gz`, 444 matchs).
- Ensuite : événements de match publics (dépôt `peteowen1/pannadata`, version `opta-latest`), lus par blocs.
- Le xG reproduit la valeur Understat de chaque tir (`understat_mirror/xg.ubj`, construit par
  `train/build_understat_xg_copy.py`).

## Concordance mesurée avec Understat

816 lignes équipe-match de 2026/27 (août à octobre), jamais utilisées pour l'apprentissage :

| Statistique | Corrélation | Écart moyen | Écart médian | Biais | Moyenne |
|---|---:|---:|---:|---:|---:|
| xG | 0,971 | 0,16 | 0,10 | +0,00 | 1,68 |
| npxG | 0,966 | 0,16 | 0,10 | +0,00 | 1,57 |
| xPts | 0,979 | 0,13 | 0,10 | 0,00 | 1,40 |
| Passes profondes | 0,984 | 0,34 | 0 | −0,02 | 7,1 |
| PPDA, passes | 0,989 | 2,8 | 1 | +0,8 | 262 |
| PPDA, actions défensives | 0,969 | 0,9 | 1 | +0,4 | 21,9 |

Effet sur les décisions, saison 2025/26 entièrement recalculée : Premier League extérieur 65 paris
communs sur 66 ; nuls Bundesliga 30 sur 41. Le modèle allemand réagit à de très petits écarts de xG.

## Garde-fous

- Un match n'est accepté que si ses buts dans les événements égalent le score officiel.
- Un club dont le dernier match n'est pas encore reçu voit ses prochaines affiches ignorées.
- Flux de plus de 4 jours, club ou match manquant : retour au mode « cotes seules ».
- L'archive et la table des clubs valent pour 2026/27 uniquement : à refaire pour 2027/28.

## Limite à connaître

Le dépôt source est tenu par un tiers et n'affiche aucune licence. Le site n'en republie pas les
événements, seulement des moyennes par club. À remplacer par un fournisseur sous contrat si le site
devient commercial.

## Filtre de prudence et mise de référence (31 décembre 2026)

Un nouveau pari doit rester rentable (> 2 %) en ne croyant qu'à la moitié de l'écart entre le modèle et
le marché (`inference/best_prices.py`). Rejeu 2023 à 2026 des quatre stratégies : 949 paris à +15,4 %
contre 1 040 à +12,2 % (écart à 95 % : +0,6 à +5,7 points, sans correction pour les dix variantes
essayées). La mise de référence passe de 5 % à 2 % du budget : sans avantage réel, le risque de ruine
sur 200 paris passe de 34 % à 2 %. Les paris déjà publiés ne sont jamais réévalués.

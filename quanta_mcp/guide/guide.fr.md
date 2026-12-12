<!-- runbot-mcp method guide, French: a faithful translation of guide.en.md, same section ids. Served by the
     free tool quanta_guide(lang="fr"); the legal notice (quanta_mcp/legal/notice.en.md, English only until a
     reviewed French text exists) is put at its head when served. Rules (tests pin them): every line of a
     section starts "- Suggestion :" or "- Fait moteur :"; no indicator is named; every "Fait moteur" line is
     checked against the engine constant it states, by a test on the engine side. -->
# Guide de méthode pour les agents qui utilisent Runbot

Ce guide est facultatif : ce sont des suggestions pour aider, rien n'y est obligatoire et rien n'y est une
promesse de résultat. Une ligne « Suggestion » est de la méthode ; une ligne « Fait moteur » décrit le
fonctionnement du moteur. Il ne nomme aucun indicateur : le choix des indicateurs revient à l'utilisateur.
L'avis juridique de ce service (`quanta_legal`, en anglais pour l'instant) s'applique à tout le guide.

<!-- section: build -->
## Construire une stratégie

- Suggestion : combinez 2 à 3 indicateurs de familles différentes dans une même stratégie ; cela élargit ce qu'une recherche peut trouver.
- Suggestion : lancez environ 3 backtests pour fixer les fondamentaux (les indicateurs et leurs déclencheurs), puis une courte optimisation. Un backtest n'a pas besoin d'être positif avant d'optimiser : le rendre positif, c'est le rôle de l'optimiseur.
- Suggestion : commencez par une optimisation de 5 minutes (15 minutes quand la stratégie a beaucoup d'indicateurs et de règles, par exemple plus de 3 indicateurs et 6 déclencheurs).
- Suggestion : si le résultat est négatif ou faible, revoyez les fondamentaux (ajoutez, retirez ou modifiez des règles et des déclencheurs), puis lancez une nouvelle optimisation de 5 minutes ou de 15 minutes.
- Suggestion : quand les fondamentaux tiennent, ou que le résultat est déjà correct, lancez une optimisation de 60 minutes pour pousser la stratégie plus loin ; elle aide surtout quand la stratégie a déjà plusieurs indicateurs et déclencheurs.
- Fait moteur : une optimisation dure 2, 5, 15 ou 60 minutes (duration_secs 120, 300, 900 ou 3600).
- Suggestion : lancez des backtests de simulation (what-if) autour des paramètres que vous gardez : les voisins doivent rester bons (un plateau) ; quand seules les valeurs exactes fonctionnent, le résultat est probablement sur-ajusté.
- Suggestion : testez les déclencheurs d'un indicateur un par un sur un noyau fixe, pas seulement le premier.
- Suggestion : servez-vous de la logique des signaux comme d'un levier : majorité ou unanimité, nombre de signaux requis, et vetos d'arrêt comme filtres de régime.
- Suggestion : sur les contrats courts, essayez de calculer les indicateurs en avance (un décalage avant la clôture de la bougie).
- Suggestion : essayez les idées risquées sur des copies de travail et reportez ce qui marche ; donnez à chaque copie un nouveau nom pour qu'elle ne soit jamais confondue avec l'originale.

<!-- section: validate -->
## Valider

- Suggestion : gardez une période d'entraînement et une période cachée juste après ; construisez et optimisez sur la période d'entraînement seulement, et terminez chaque optimisation avant le début de la période cachée.
- Suggestion : sur les perpétuels, entraînez sur 275 jours et gardez les 90 jours suivants cachés ; sur Polymarket et GLGL, entraînez sur 60 jours et gardez les 15 jours suivants cachés (le découpage que Runbot utilise pour ses propres recherches).
- Suggestion : lisez la période cachée au plus 3 fois par candidat et notez ce qui a changé entre deux lectures ; chaque lecture de plus affaiblit le test, car le candidat s'y ajuste en partie.
- Suggestion : vérifiez les deux moitiés de la période d'entraînement : une stratégie qui ne gagne que sur une moitié est fragile.
- Suggestion : des repères, plus souples que ceux d'un expert : un ratio rendement sur drawdown autour de 5, aucun mois négatif, une courbe de PnL aussi droite que possible.
- Suggestion : visez au moins 200 trades par mois sur Polymarket et au moins 200 paris par mois sur GLGL (là, l'unité est le pari réglé) ; à ratio similaire, préférez la variante qui trade le plus.
- Suggestion : considérez qu'un candidat tient quand son rythme sur la période cachée (PnL par jour) atteint au moins 25 % de son rythme d'entraînement ; quand ce ne sont pas les mêmes candidats, proposez à la fois le plus gros PnL sur la période cachée et le meilleur rythme, et laissez l'utilisateur choisir.
<!-- Pending legal review (#3389 Q10): the next line was softened from the original (no advice to raise the stake). Same meaning as the English line; swap both together. -->
- Suggestion : comparez les candidats sur le rendement par unité de drawdown plutôt que sur le rendement annuel (APR) seul, et expliquez ce ratio à l'utilisateur : le rendement et le drawdown varient tous deux linéairement avec la mise, donc le ratio n'en dépend pas. La mise est la décision de l'utilisateur : une mise plus grande augmente ensemble le rendement et le drawdown et, sur les perpétuels à effet de levier, le risque de liquidation. Affichez l'APR à la mise actuelle de l'utilisateur.

<!-- section: report -->
## Conserver et rendre compte

- Suggestion : conservez un candidat sous forme de copie figée qui n'est plus jamais modifiée, nommée avec ses stats d'entraînement et de période cachée.
- Suggestion : livrez chaque stratégie conservée avec sa courbe de PnL et ce dont l'utilisateur a besoin pour la retrouver (son nom et son id).
- Suggestion : prévenez l'utilisateur dès qu'un candidat passe la période cachée, avec son nom et son id, ses stats, sa corrélation avec les stratégies déjà conservées (d'après leur PnL quotidien) et sa courbe de PnL.
- Suggestion : présentez chaque chiffre comme un résultat sur des données passées, jamais comme une prévision.

<!-- section: expeditions account -->
## Expéditions

- Suggestion : une Expédition applique cette méthode pour l'utilisateur de bout en bout (éclaireurs, manches, une période cachée scellée) ; lancez-en une quand l'utilisateur veut que toute la recherche soit faite pour lui.
- Fait moteur : une Expédition sur les perpétuels s'entraîne sur 275 jours et garde les 90 jours suivants cachés (au moins 60).
- Fait moteur : une Expédition sur Polymarket ou GLGL s'entraîne sur 60 jours et garde les 15 jours suivants cachés.
- Fait moteur : sur les perpétuels, le juge d'une Expédition demande au moins 30 trades dans chaque moitié de la période d'entraînement et 20 sur la période cachée.
- Fait moteur : sur Polymarket, le juge d'une Expédition demande au moins 60 trades sur les contrats de 5 minutes et 30 sur les contrats de 15 minutes, dans chaque moitié de la période d'entraînement et sur la période cachée.
- Fait moteur : sur GLGL, le juge d'une Expédition demande au moins 300 paris réglés dans chaque moitié de la période d'entraînement et 300 sur la période cachée.

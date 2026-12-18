# JobHunter AI

Prototype local et pedagogique : un agent Copilot choisit ses recherches web,
consulte Tavily et restitue des pistes accompagnees de sources. Ce n'est pas
encore l'application complete de suivi des candidatures.

## Perimetre actuel

- Criteres et limites configurables dans un fichier JSON valide.
- Un seul agent, un seul outil : `search_jobs`.
- Par defaut : 3 recherches Tavily basic, 5 resultats par recherche,
  6 tours de modele et 180 secondes d'attente pour la reponse.
- Requetes, objectifs brefs, extraits sources, erreurs, usage en tokens lorsqu'il
  est fourni et motif d'arret dans un journal JSONL local.
- Rapport JSON structure ; les identifiants de sources inconnus sont refuses.
- Stockage PostgreSQL manuel et separe de la recherche : import des seules
  recommandations, decisions, entreprises et candidatures.
- Proposition de mise a jour des criteres apres un feedback, avec validation.
- Aucun envoi de candidature, contact, acces Gmail ou lecture de CV.
- Pas de scraping direct des sites d'emploi ni de verification automatique
  des pages finales. Une piste n'est pas une offre dont l'ouverture est prouvee.

L'agent choisit et adapte ses requetes ; l'application impose les limites et
valide les references. Les objectifs de recherche sont de courtes explications
d'actions, pas une exposition du raisonnement interne du modele.

## Installation reproductible

Prerequis : Python 3.12+ et [uv](https://docs.astral.sh/uv/).

```bash
uv sync --locked
uv run python -m copilot download-runtime --in-process
cp config.example.json config.local.json
uv run jobhunter --check-config
```

Modifier `config.local.json` pour definir ses propres criteres. Le fichier est
ignore par Git. L'exemple ne contient ni CV, ni nom, ni adresse personnelle.
Les preferences sont ici interpretees par le modele, pas encore par un moteur
deterministe de filtrage : les recommandations doivent etre relues.

Le runtime est telecharge avec verification de somme de controle par le SDK.
Le programme utilise un processus separe, un repertoire de travail temporaire,
une liste blanche d'un seul outil et le refus explicite des autres demandes de
permission. Il verifie les outils exposes avant toute requete au modele.
Instructions personnalisees, extensions, hooks et memoire sont desactives.
Le mode SDK `coding-agent` permet l'acces a la connexion CLI dans le trousseau
systeme ; ses capacites sont restreintes par la configuration de la session.
Ce n'est pas un bac a sable du systeme d'exploitation ni un mode multi-utilisateur.

## Comptes et absence de depenses supplementaires

### Tavily

Creer son propre compte sur [Tavily](https://www.tavily.com/pricing), choisir
l'offre gratuite sans carte bancaire et **ne pas activer PayGo ou un forfait
payant**. L'offre annonce 1000 credits mensuels ; une recherche basic coute
1 credit. Tarifs et conditions peuvent evoluer.

Chaque utilisateur utilise sa propre cle. Ne jamais la coller dans une
conversation, un fichier suivi par Git ou une commande conservee en historique.
Depuis le dossier du projet, copier l'exemple sans ecraser un `.env` existant,
puis restreindre ses droits :

```bash
(umask 077; cp -n .env.example .env)
chmod 600 .env
nano .env
```

Dans l'editeur, renseigner la ligne suivante avec sa cle,
puis enregistrer et quitter (`Ctrl+O`, Entree, `Ctrl+X` dans nano) :

```dotenv
TAVILY_API_KEY=coller_la_cle_ici
```

Le fichier `.env` est ignore par Git mais reste **en clair** : ne pas le partager,
et proteger aussi ses sauvegardes. Sur Linux et macOS, le programme refuse de le
lire si ses permissions autorisent l'acces aux autres utilisateurs. La recherche
charge `TAVILY_API_KEY` depuis le `.env` du dossier courant. Une variable
d'environnement de meme nom est ignoree ; si la cle manque dans `.env`, une erreur
est affichee.
La cle reste dans le processus Python et l'en-tete HTTPS vers Tavily, pas dans
les arguments de l'outil, le prompt ou les journaux applicatifs.

### Copilot

L'abonnement Copilot est utilise : ses quotas continuent de s'appliquer.
**Avant tout test IA**, verifier dans les parametres de facturation GitHub que
les depenses supplementaires sont bloquees a 0 avec arret d'utilisation.
Le programme ne peut pas certifier ce reglage a ta place.

La limite SDK de 30 AI Credits est un **plafond souple**, controle apres les
reponses : elle ne remplace pas le blocage de facturation du compte.
Le nombre de tours limite les echanges, pas une somme d'argent. Les recherches
Tavily n'ont pas de relance automatique et les erreurs arretent la collecte.

Suivre la [connexion officielle Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/authenticate-copilot-cli).
Node.js 22+ est necessaire pour cette commande npm, a lancer soi-meme :

```bash
COPILOT_HOME="${XDG_DATA_HOME:-$HOME/.local/share}/jobhunter-ai/copilot" \
  npx --yes @github/copilot login
```

Ce dossier d'etat est propre a l'application. Privilegier le trousseau systeme
pour les identifiants ; ne pas accepter leur stockage en clair sans en comprendre
le risque. Les variables de jeton GitHub peuvent prendre la priorite sur OAuth :
verifier le compte effectivement utilise. Aucun jeton n'est demande par le projet.
Les variables de fournisseur alternatif `COPILOT_PROVIDER_BASE_URL`,
`COPILOT_PROVIDER_API_KEY` et `COPILOT_OFFLINE` sont refusees pour eviter BYOK.

## Recherche reelle

Depuis le dossier du projet, une fois les comptes configures :

```bash
uv run jobhunter --confirm-free-accounts
```

Le drapeau confirme les verifications de facturation ; il ne les effectue pas.
Chaque lancement est manuel, sans planificateur. Le modele peut etre change
dans la configuration pour un modele disponible sur le compte.

La recherche utilise les criteres du fichier JSON, sans lire les feedbacks
directement dans PostgreSQL. Seules les propositions de criteres acceptees
sont prises en compte lors des recherches suivantes.

Les resultats se trouvent dans `output/<date>-<identifiant>/` :

- `events.jsonl` : execution observable, y compris les echecs ;
- `report.json` : synthese, recommandations referencees par `source_id`, points
  a verifier, extraits et URL provenant de Tavily, horodatage de recuperation.

Un echec donne un code de sortie non nul et ne produit pas de rapport de succes.
Une recherche valide sans piste peut produire une liste de recommandations vide.
Un rapport sans aucun appel de recherche est refuse.

## Suivi PostgreSQL manuel

Utiliser une **base dediee** et un utilisateur sans droits superutilisateur,
autorise a se connecter et a creer un schema dans cette base. Leur creation et
leurs droits sont a definir avec l'administrateur PostgreSQL : aucune base ni
aucun utilisateur n'est cree automatiquement par ce programme. Ne pas utiliser
une base contenant des donnees sans rapport avec le projet.

Dans le `.env` protege, ajouter l'URL de cette base (encoder les caracteres
speciaux de l'utilisateur et du mot de passe selon le format URI PostgreSQL) :

```dotenv
JOBHUNTER_DATABASE_URL=postgresql://UTILISATEUR:MOT_DE_PASSE@localhost:5432/NOM_BASE
```

Cette valeur est lue uniquement depuis le `.env` du dossier courant. Ne pas
communiquer l'URL ni la placer dans une commande, car elle contient un mot de
passe. Le fichier et les donnees PostgreSQL ne sont pas chiffres par le projet.

Apres verification de la destination, initialiser **explicitement** le schema
`jobhunter` :

```bash
uv run jobhunter-store init
```

L'initialisation est transactionnelle et relancable ; elle refuse un schema
`jobhunter` existant sans version reconnue. Elle modifie uniquement la base
indiquee. La recherche IA n'ecrit jamais automatiquement dans PostgreSQL.

Exemples d'operations manuelles :

```bash
uv run jobhunter-store import output/DOSSIER_DU_RAPPORT/report.json
uv run jobhunter-store list
uv run jobhunter-store feedback 1 interested --reason "Profil adapte"
uv run jobhunter-store feedback-history
uv run jobhunter-store review-feedback 1
uv run jobhunter-store company "Entreprise exemple"
uv run jobhunter-store application 1 --type spontaneous --date 2026-12-01 --status envoyee
uv run jobhunter-store application 1 --type offer --lead-id 1 --date 2026-12-02 --status envoyee
```

Remplacer les identifiants par ceux affiches par les commandes. Une decision
peut aussi etre `not_interested` ; les decisions successives sont conservees.
`list` affiche la derniere decision pour chaque piste. Seules les sources
recommandees sont importees, sans garantie qu'il s'agisse d'offres ouvertes.
Un rapport identique importe deux fois ne cree pas de doublon.
Apres l'enregistrement d'une decision, le programme propose d'appeler Copilot
pour formuler une modification des criteres. Confirmer d'abord l'appel et son
cout potentiel ; le titre de la piste, la decision, sa raison et les criteres
existants seront transmis a Copilot. Ne pas saisir de donnees personnelles ou
confidentielles dans ces champs. Apres affichage de la proposition, une seconde
confirmation est necessaire avant toute modification du fichier JSON. Une
proposition peut aussi conclure qu'aucune modification n'est necessaire.

Le feedback reste enregistre en cas de refus ou d'echec. La commande
`feedback-history` affiche les identifiants ; `review-feedback ID` permet de
relancer une proposition avec les memes confirmations. Les deux commandes
`feedback` et `review-feedback` acceptent `--config CHEMIN` pour choisir un
autre fichier que `config.local.json`. Les criteres peuvent aussi etre modifies
manuellement. Le fichier est compare a sa version initiale avant l'ecriture ;
une difference est refusee. Les sauvegardes de l'application sont serialisees
par un fichier de verrouillage `.<nom-du-fichier>.lock` dans le meme dossier :
il peut rester apres l'utilisation et ne doit pas etre supprime pendant celle-ci.
Ce verrou ne protege pas contre les modifications manuelles concurrentes.
La modification reserialise le JSON.

L'historique des candidatures est stocke, mais son affichage et son export ne
sont pas encore implementes.
Aucune candidature n'est envoyee automatiquement.

## Donnees et limites

Les criteres sont transmis a Copilot pendant la recherche ; Tavily recoit les
requetes generees. Un feedback n'est transmis a Copilot pour proposition qu'apres
confirmation de l'utilisateur.
Les extraits web sont transmis a Copilot et conserves dans les sorties locales.
Ne pas mettre de donnees personnelles ou confidentielles dans les criteres.
Le programme ne transmet pas de CV ni d'email, auxquels il n'a pas acces.
Les sessions du runtime sont conservees dans le dossier d'etat indique plus haut ;
les journaux et sorties ne sont pas chiffres. Ne pas les publier sans relecture.

Les extraits sont traites comme des donnees non fiables, jamais des instructions.
La validation des references ne prouve ni la veracite des informations ni
l'eligibilite de chaque piste. Salaire, lieu, teletravail, deplacements et
ouverture de l'offre restent a confirmer. Les dates estimees par Tavily ne sont
pas des dates de publication garanties.

Gmail en lecture seule, tableau de bord et export restent a construire.
Cartographie et aide aux CV/lettres sont des etapes ulterieures.
SQLite ne fait pas partie du projet.

## Verification sans comptes

```bash
uv run pytest -q
uv run mypy src tests
uv run ruff check .
uv run ruff format --check .
uv run jobhunter --config config.example.json --check-config
```

Les tests utilisent des reponses HTTP simulees : ils ne consomment aucun quota.
Sans `JOBHUNTER_TEST_DATABASE_URL`, les tests d'integration PostgreSQL sont
ignores. Pour les lancer localement, fournir cette variable uniquement vers
une base de test vide et jetable ; les tests ouvrent une transaction annulee a
la fin de chaque test. Ils ne doivent pas viser une base personnelle.
Ils ne valident pas la pertinence des annonces reelles ni le fonctionnement
avec un abonnement donne. La validation complete necessite un vrai appel
agent -> Tavily -> rapport source, apres configuration locale des comptes.

La CI GitHub Actions execute ces verifications sous Python 3.12 lors des push,
des pull requests et sur lancement manuel. Elle installe les dependances depuis
`uv.lock` ; elle n'a besoin ni de `.env`, ni de secrets ou de comptes Copilot
et Tavily, et n'effectue aucune recherche reelle.
Elle lance aussi les tests PostgreSQL sur un service jetable, avec des
identifiants de test propres a la CI.

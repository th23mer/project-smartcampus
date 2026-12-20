# ADR-07 · Architecture agentique (SA-61)

> Décision de Thamer du 16/12/2026, complétée le 19/12/2026 (un seul agent : `graph.py`).
> Ce document la consigne pour SA-61 ; il ne la rediscute pas. Détail du code :
> `backend/app/agents/README.md`. Schéma : [`docs/agent-graph.mmd`](../docs/agent-graph.mmd).

## 1. Contexte et besoins

L'agent conseille les candidats de l'IIT et de l'ISB (formations, conditions, frais, orientation)
et les accompagne dans des démarches (préinscription, rendez-vous, entretien, équivalence).
L'architecture doit tenir compte de :

- **un petit modèle** : Qwen3-14B en 4 bits (repli Qwen3 4B, Qwen3-8B validé par réglage),
  hébergé sur **Google Colab**, qui peut couper et changer d'URL ;
- **trois façons d'écrire** : français, derja en lettres arabes et Arabizi ;
- **officiel ou rien** : l'agent ne donne que des données publiées et valides, avec leur source ;
- **le LLM ne calcule jamais** un montant, une date, une éligibilité, un droit ou un statut
  (exemple réel : « 556 DT/9 mois » transformé en « ~6 672 DT/an ») ;
- **aucune écriture sans confirmation explicite** de l'utilisateur ;
- **démarches en plusieurs étapes** qu'on doit pouvoir reprendre au message suivant ;
- **cibles de latence** de SA-4 (réponse complète p95 < 10 s) et **panne du LLM** gérée sans
  texte inventé (secours déterministe) ;
- un graphe **montrable à la soutenance**.

## 2. Options comparées

| Option | Complexité | Coût (appels LLM, GPU Colab) | Performance / latence | Fiabilité avec un petit modèle | Adéquation aux besoins |
|---|---|---|---|---|---|
| **A.** 5 agents spécialisés + orchestrateur (plan initial) | Forte : 6 prompts, transferts entre agents, état partagé | Élevé : au moins 2 appels par message (orchestrateur puis spécialiste) | Lente : appels en chaîne | Faible : chaque transfert est une occasion d'erreur | Couvre tout, mais au prix le plus élevé |
| **B.** Un agent libre avec outils (boucle ReAct), sans scénario | Faible | Moyen à élevé : chaque message passe par le LLM, plusieurs étapes possibles | Variable | Moyenne : bon pour les questions, risqué pour les démarches en plusieurs étapes | Pas de reprise structurée des démarches ; confirmation avant écriture difficile à garantir |
| **C.** Parcours entièrement codé, sans LLM | Moyenne : tous les cas à prévoir | Nul | Rapide | Totale sur les cas prévus | Ne répond pas aux questions libres, ni en derja / Arabizi hors motifs |
| **D.** **Un agent + 4 scénarios guidés, LangGraph, état dans PostgreSQL** (retenue) | Moyenne : un graphe, un registre d'outils | Faible : aucun appel pour un bouton ou une intention évidente, un appel court pour une réponse ambiguë, 5 étapes au plus pour une question libre | Rapide sur les chemins codés ; boucle libre bornée (5 étapes, 45 s) | Bonne : le LLM ne choisit que dans des listes fournies par le code | Questions libres **et** démarches reprises, écriture seulement dans un scénario confirmé |

## 3. Décision

**Option D** : un seul agent (`backend/app/agents/graph.py`) et quatre scénarios guidés
(`preregistration`, `appointment`, `interview_mcq`, `equivalence`), orchestrés avec **LangGraph**,
l'état de chaque conversation étant conservé dans **PostgreSQL** (checkpointer, `thread_id` =
conversation).

Raisons :

1. **Le code d'abord, le LLM quand il le faut** : un bouton ou une intention évidente ne coûte
   aucun appel ; c'est plus fiable, plus rapide et résiste aux coupures de Colab.
2. **Petit modèle** : moins d'appels et des choix fermés (listes calculées par le code) réduisent
   les erreurs.
3. **Reprise des démarches** : un scénario s'interrompt sur une question (`interrupt()`) et reprend
   au message suivant (`Command(resume=...)`), même après redémarrage du serveur.
4. **Schéma montrable** : le graphe est exporté en Mermaid depuis le code
   (`backend/scripts/export_agent_graph.py`) et suit toujours le code.
5. **Un seul agent** (19/12) : deux agents avaient été écrits en parallèle ; `graph.py` est gardé,
   avec les cartes sources, le nettoyage du raisonnement et l'heure réelle des étapes repris de
   SA-62.

Options écartées : A (remplacée le 16/12 : trop d'appels et de transferts pour un petit modèle),
B (pas de garantie sur les démarches ni sur la confirmation), C (ne couvre pas les questions
libres ni la derja).

## 4. Qui fait quoi

### Ce que le LLM décide

- Répondre à une **question libre** et choisir quels **outils de lecture** appeler, avec quels
  arguments (le code les valide).
- Dans un scénario, **choisir une valeur parmi la liste** fournie par le code quand la réponse
  écrite est ambiguë (schéma JSON avec `enum`).
- **Formuler** la réponse à partir des résultats des outils.

Il ne voit jamais les outils d'écriture et ne fournit jamais l'identité de l'appelant.

### Ce que le backend fait (code déterministe)

- **Routage** : bouton (vérifié : il doit venir du dernier message de l'assistant), intention
  évidente reconnue par motifs (français, derja, Arabizi), reprise d'un scénario en attente.
- **Calculs et règles** : montants (`get_fees`), conditions, éligibilité, orientation, droits,
  statuts, créneaux, calcul des équivalences.
- **Outils** : registre unique (`tools_registry.py`), validation Pydantic, contexte de l'appelant
  injecté, droits, outil désactivé par l'admin refusé (SA-67).
- **Écritures** : seulement depuis un scénario, après confirmation explicite
  (`create_preregistration` aujourd'hui).
- **Sources** : cartes sources relevées par le code dans les résultats des outils (8 au plus).
- **Limites et secours** : 5 étapes et 45 s par tour, une erreur d'outil tolérée, puis réponse
  fixe ; LLM absent → 503 / 504 et secours déterministe, aucun texte généré.
- **Journal** : chaque étape dans `agent_action_log`.

### Ce que l'humain valide

- **Admission et refus** : un refus est toujours humain ; le code signale une inéligibilité sans
  rejeter.
- **Orientation officielle** : la recommandation de l'agent reste indicative.
- **Équivalence** : le staff décide ligne par ligne ; l'IA propose et explique.
- **Publication** des données officielles et des documents ; confirmation des tarifs et
  conditions importés en brouillon.
- **Contact humain** proposé dès que l'agent ne peut pas conclure sans risque.

## 5. Routes du graphe

| Route | LLM | Quand |
|---|---|---|
| `action` | non | clic sur un bouton simple |
| `intent` | non | demande évidente reconnue par motifs |
| `scenario_code` | non | réponse comprise par le code dans un scénario |
| `scenario_llm` | court | réponse ambiguë : le LLM choisit dans une liste |
| `agent` | oui | question libre : agent ⇄ outils |
| `fallback` | non | texte fixe + contact humain |

| Scénario | État au 20/12/2026 |
|---|---|
| `preregistration` | actif (SA-74) |
| `appointment` | squelette ; l'API SA-75 existe |
| `interview_mcq` | squelette (SA-78 à 80) |
| `equivalence` | squelette ; l'API SA-70 à 72 existe |

## 6. Conséquences

- Ajouter une capacité = ajouter un **outil** au registre ou un **scénario**, jamais un second
  agent ni un second registre.
- La sécurisation des actions (droits avant chaque action, limite des appels répétés,
  confirmation explicite imposée par le code) est l'objet de **SA-63**.
- Pas encore construit : vérificateur de chiffres en sortie, garde-fou d'entrée, flux SSE,
  détection de langue et repli par langue.

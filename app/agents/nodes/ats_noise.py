"""
Words of a French job ad that name no skill: they must not become demands.

Stored WITHOUT accents, like the stopwords of the ATS node. Only words that
cannot name a skill belong here: "analyse", "test" or "design" stay out, even
though they also read as verbs.
"""


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Verbs a job ad addresses to its reader. The "-ez" forms need no entry: the
# tokenizer drops them by their ending.
VERBS = _words("""
    accompagner accompagne accompagnons animer anime animons apporter apporte apportons
    assurer assure assurons collaborer collabore collaborons concevoir concoit concois
    concevons concevra concevrai construire construit construisons contribuer contribue
    contribuons definir definit definissons deployer deployons developper developpe
    developpons evoluer evolue evoluerez garantir garantit garantissons gerer gere gerons
    integrer integrons intervenir intervient intervenons maintenir maintient maintenons
    maitriser mener mene menons mettre participer participe participons piloter pilotons
    proposer realiser realise realisons rediger redige redigeons renforcer renforce
    renforcons suivre suivons rejoindrez serez serait seraient sera saurez automatiser
    fiabiliser ameliorer ameliore ameliorons optimiser analyser tester accompagnerez
""")

# How long, and on what terms.
DURATIONS_AND_TERMS = _words("""
    ans annuel mensuel minimum maximum duree debutant cdi cdd teletravail
    bureau bureaux personne personnes
""")

# What says how much a thing is wanted.
WISHES = _words("""
    apprecie appreciee apprecies appreciees souhaite souhaitee souhaites souhaitees
    requis requise requises exige exigee exiges exigees attendu attendue attendus attendues
    ideal ideale idealement atout atouts indispensable necessaire bienvenu bienvenue
    maitrise maitrisee courant courante solide solides bonne bonnes premiere premier sein
""")

# The larger French towns. Names that are also everyday words ("Gap", "Sens",
# "La Défense") are left out.
CITIES = _words("""
    paris marseille lyon toulouse nice nantes montpellier strasbourg bordeaux lille rennes
    reims toulon grenoble dijon angers nimes villeurbanne clermont-ferrand aix-en-provence
    brest tours amiens limoges annecy perpignan boulogne-billancourt metz besancon orleans
    rouen mulhouse caen nancy saint-denis argenteuil montreuil roubaix tourcoing nanterre
    avignon creteil poitiers versailles courbevoie pau colombes rueil-malmaison antibes
    cannes calais merignac drancy rochelle ajaccio saint-nazaire colmar issy-les-moulineaux
    levallois-perret quimper valence pessac ivry-sur-seine cergy troyes chambery niort
    lorient sarcelles vannes bayonne puteaux massy labege blagnac sophia antipolis
    saint-etienne le-mans mans saint-herblain cesson-sevigne villeneuve-d-ascq
    ile-de-france
""")

NOISE: frozenset[str] = VERBS | DURATIONS_AND_TERMS | WISHES | CITIES

"""
Unit tests for ATS scoring module.

Tests keyword extraction, ATS score computation, and edge cases.
"""

import pytest

from app.agents.nodes.ats import compute_ats_score, extract_keywords, extract_vocabulary, tokenize


class TestExtractKeywords:
    """Tests for the keyword extraction function."""

    def test_returns_list_of_strings(self):
        result = extract_keywords("Python developer with Django experience")
        assert isinstance(result, list)
        assert all(isinstance(k, str) for k in result)

    def test_removes_stopwords_french(self):
        result = extract_keywords("le développeur avec les compétences")
        assert "le" not in result
        assert "les" not in result
        assert "avec" not in result

    def test_reads_the_same_offer_in_plain_text_and_in_markdown(self):
        plain = "Développeur Python\nNos API avec FastAPI, C++ et Node.js\nVoir l'annonce"
        markdown = (
            "# Développeur __Python__\n\n- Nos API avec **FastAPI**, `C++` et _Node.js_\n\n"
            "Voir [l'annonce](https://jobs.example.org/backend?utm_source=x)\n"
            "![logo](https://cdn.example.org/logo.png) www.example.org/poste&nbsp;<br/>"
        )
        assert extract_keywords(markdown) == extract_keywords(plain)

    def test_keeps_text_between_angle_brackets_and_parentheses(self):
        result = extract_keywords("Docker (Kubernetes) si latence < 5 ms et débit > 10")
        assert {"docker", "kubernetes", "latence", "debit"} <= set(result)

    def test_removes_stopwords_english(self):
        result = extract_keywords("the developer with the skills")
        assert "the" not in result
        assert "with" not in result

    def test_removes_short_tokens(self):
        result = extract_keywords("xy zw developer")
        # Tokens under 3 chars are noise unless they are known tech terms.
        assert "xy" not in result
        assert "zw" not in result

    def test_keeps_short_tech_tokens(self):
        result = extract_keywords("AI ML JS CI developer")
        # These are real skills despite being 2 chars — see SHORT_TECH_TOKENS.
        assert {"ai", "ml", "js", "ci"} <= set(result)

    def test_folds_accents(self):
        result = extract_keywords("Développement de données et fonctionnalités")
        # Accents must not truncate the word ("développement" -> "veloppement").
        assert "developpement" in result
        assert "donnees" in result
        assert "fonctionnalites" in result
        assert "veloppement" not in result

    def test_accented_cv_matches_unaccented_job(self):
        vocabulary = extract_vocabulary("Expérience en développement de données")
        score, found, missing = compute_ats_score(vocabulary, ["developpement", "donnees"])
        assert score == 100
        assert missing == []

    def test_top_n_limit(self):
        text = " ".join([f"keyword{i}" for i in range(100)])
        result = extract_keywords(text, top_n=10)
        assert len(result) <= 10

    def test_empty_text(self):
        result = extract_keywords("")
        assert result == []

    def test_case_insensitive(self):
        result = extract_keywords("Python PYTHON python")
        # All same word — should appear once in results
        assert result.count("python") == 1

    def test_tech_keywords_preserved(self):
        result = extract_keywords("Docker Kubernetes React Node.js PostgreSQL")
        keywords_lower = [k.lower() for k in result]
        assert "docker" in keywords_lower
        assert "kubernetes" in keywords_lower
        assert "react" in keywords_lower


class TestComputeATSScore:
    """Tests for the ATS score computation function."""

    def test_perfect_match(self):
        keywords = ["python", "django", "postgresql"]
        score, found, missing = compute_ats_score(keywords, keywords)
        assert score == 100
        assert set(found) == set(keywords)
        assert missing == []

    def test_no_match(self):
        cv_keywords = ["java", "spring", "mysql"]
        job_keywords = ["python", "django", "postgresql"]
        score, found, missing = compute_ats_score(cv_keywords, job_keywords)
        assert score == 0
        assert found == []
        assert set(missing) == set(job_keywords)

    def test_partial_match(self):
        cv_keywords = ["python", "django", "java"]
        job_keywords = ["python", "django", "postgresql"]
        score, found, missing = compute_ats_score(cv_keywords, job_keywords)
        assert score == pytest.approx(67, abs=1)  # 2/3 = 66.7%
        assert "python" in found
        assert "django" in found
        assert "postgresql" in missing

    def test_empty_job_keywords(self):
        score, found, missing = compute_ats_score(["python"], [])
        assert score == 0
        assert found == []
        assert missing == []

    def test_empty_cv_keywords(self):
        job_keywords = ["python", "django"]
        score, found, missing = compute_ats_score([], job_keywords)
        assert score == 0
        assert found == []
        assert set(missing) == set(job_keywords)

    def test_score_capped_at_100(self):
        job_keywords = ["python"]
        cv_keywords = ["python", "django", "flask", "fastapi"]
        score, _, _ = compute_ats_score(cv_keywords, job_keywords)
        assert score <= 100

    def test_score_is_integer(self):
        score, _, _ = compute_ats_score(["python", "java"], ["python", "django"])
        assert isinstance(score, int)


# The application's example offer (its analyser/_lib/example-offer.ts).
EXAMPLE_OFFER = """Développeur backend Python, Nantes

Vous concevez nos API avec FastAPI et PostgreSQL, fiabilisez les traitements avec Airflow et déployez sur Kubernetes.

5 ans de Python, Docker, tests automatisés. Kafka apprécié."""

FRONT_OFFER = """Développeur Front-End React — CDI à Lyon
Au sein de l'équipe, vous développerez des interfaces avec React, TypeScript et Vue.js.
Concevoir des composants accessibles, participer aux revues de code.
3 années d'expérience minimum, idéalement en SaaS. La maîtrise de Figma serait un atout.
Télétravail possible, bureaux à Villeurbanne."""

DATA_OFFER = """Data Analyst (H/F) - Bordeaux ou Toulouse
Nous recherchons une personne pour analyser les données de vente.
Vous maîtrisez SQL, Power BI et Excel ; Python est un plus, Tableau souhaité.
Poste en CDD de 18 mois. Une première expérience de 2 ans est exigée."""

OPS_OFFER = """Ingénieur DevOps à Aix-en-Provence / Marseille
Vos missions : assurer la disponibilité, automatiser les déploiements avec Terraform et Ansible,
contribuer à la supervision (Grafana, Prometheus). Linux et AWS requis. Anglais courant apprécié.
Nous concevons et maintenons une plateforme CI/CD."""


@pytest.mark.parametrize(
    ("offer", "noise", "skills"),
    [
        (
            EXAMPLE_OFFER,
            {"ans", "apprecie", "concevez", "deployez", "fiabilisez", "nantes"},
            {"python", "fastapi", "postgresql", "docker", "kubernetes", "airflow", "kafka"},
        ),
        (
            FRONT_OFFER,
            {"lyon", "villeurbanne", "developperez", "concevoir", "participer", "minimum",
             "idealement", "atout", "serait", "cdi", "teletravail", "maitrise", "bureaux"},
            {"react", "typescript", "vue.js", "composants", "accessibles", "code", "saas", "figma"},
        ),
        (
            DATA_OFFER,
            {"bordeaux", "toulouse", "ans", "maitrisez", "souhaite", "exigee", "cdd", "personne"},
            {"data", "analyst", "donnees", "sql", "power", "excel", "python", "tableau"},
        ),
        (
            OPS_OFFER,
            {"aix-en-provence", "marseille", "assurer", "contribuer", "concevons", "maintenons",
             "requis", "apprecie", "courant"},
            {"devops", "terraform", "ansible", "grafana", "prometheus", "linux", "aws", "anglais",
             "supervision", "deploiements"},
        ),
    ],
    ids=["example", "front", "data", "ops"],
)
def test_a_french_offer_asks_for_skills_only(offer, noise, skills):
    keywords = set(extract_keywords(offer))
    assert not noise & keywords
    assert skills <= keywords


def covered(cv: str, offer: str) -> tuple[list[str], list[str]]:
    _, found, missing = compute_ats_score(extract_vocabulary(cv), extract_keywords(offer))
    return found, missing


@pytest.mark.parametrize(
    ("masculine", "feminine"),
    [
        ("Développeur", "Développeuse"),
        ("Vendeurs", "Vendeuses"),
        ("Rédacteur", "Rédactrice"),
        ("Acteur", "Actrice"),
        ("Infirmier", "Infirmière"),
        ("Technicien", "Technicienne"),
        ("Ingénieur", "Ingénieure"),
        ("Consultant", "Consultante"),
        ("Assistant", "Assistante"),
    ],
)
def test_masculine_and_feminine_cover_each_other(masculine, feminine):
    assert covered(f"{feminine} depuis 2020", f"{masculine}")[1] == []
    assert covered(f"{masculine} depuis 2020", f"{feminine}")[1] == []


@pytest.mark.parametrize(
    "written",
    [
        "Développeur·euse", "Développeur.euse", "Développeur(se)", "Développeur/euse",
        "Développeur-se", "Développeur·euse·s", "Développeur / Développeuse", "Développeur (H/F)",
        "Développeuse (F/H/X)",
    ],
)
def test_inclusive_writing_asks_for_one_job(written):
    keywords = extract_keywords(f"{written} Python")
    assert len(keywords) == 2, keywords
    assert covered("Développeuse Python", f"{written} Python")[1] == []
    assert covered("Développeur Python", f"{written} Python")[1] == []


@pytest.mark.parametrize(
    "written",
    ["Rédacteur·rice", "Rédacteur·trice", "Technicien·ne", "Ingénieur.e", "Consultant·e·s", "Infirmier·ère"],
)
def test_other_inclusive_endings_leave_no_stray_demand(written):
    assert len(extract_keywords(written)) == 1


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("carrière", "carrier"), ("portière", "portier"), ("motrice", "moteur"),
        ("vente", "vent"), ("plante", "plant"), ("glacière", "glacier"),
    ],
)
def test_two_different_words_stay_apart(one, other):
    assert covered(one, other)[1] != []
    assert covered(other, one)[1] != []


@pytest.mark.parametrize(
    ("text", "tokens"),
    [
        ("asp.net", ["asp.net"]),
        ("node.js", ["node.js"]),
        ("ci-cd", ["ci-cd"]),
        ("client-server", ["client-server"]),
        ("front-end/e-commerce", ["front-end", "e-commerce"]),
    ],
)
def test_technical_terms_are_left_as_written(text, tokens):
    assert tokenize(text) == tokens


def test_the_demand_keeps_the_spelling_of_the_offer():
    assert extract_keywords("Développeuse expérimentée, développeur confirmé")[0] == "developpeuse"


def test_a_woman_covers_an_offer_written_in_the_masculine():
    offer = "Développeur backend (H/F) : un rédacteur technique et concepteur d'API Python, FastAPI."
    cv = "Développeuse backend, rédactrice technique, conceptrice d'API. Python, FastAPI."
    assert covered(cv, offer)[1] == []

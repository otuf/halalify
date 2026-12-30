from typing import cast

from django.conf import settings as django_settings
from django.core.cache import cache
from django.test import TestCase
from rest_framework.response import Response
from rest_framework.test import APIClient

from products.classifier import (
    ClassificationResult,
    TriggeredIngredient,
    Verdict,
    classify,
    classify_ingredient,
    parse_ingredients,
)
from products.models import Certification, Ingredient, Product

# =============================================================================
# Classifier unit tests
# =============================================================================


class IngredientParserTest(TestCase):
    """Unit tests for the raw-text parser — no DB needed."""

    def test_simple_comma_separated(self) -> None:
        self.assertEqual(parse_ingredients("Water, Sugar, Salt"), ["Water", "Sugar", "Salt"])

    def test_strips_ingredients_label_prefix(self) -> None:
        result = parse_ingredients("INGREDIENTS: Water, Sugar")
        self.assertIn("Water", result)
        self.assertIn("Sugar", result)

    def test_strips_trailing_period(self) -> None:
        result = parse_ingredients("Water, Sugar.")
        self.assertNotIn("Sugar.", result)
        self.assertIn("Sugar", result)

    def test_extracts_parenthetical_sub_ingredients(self) -> None:
        result = parse_ingredients("Enriched Flour (Wheat Flour, Niacin, Iron), Sugar")
        self.assertIn("Enriched Flour", result)
        self.assertIn("Wheat Flour", result)
        self.assertIn("Niacin", result)
        self.assertIn("Iron", result)
        self.assertIn("Sugar", result)

    def test_nested_parens_handled(self) -> None:
        result = parse_ingredients("Sauce (Water, Salt (Sea Salt)), Sugar")
        self.assertIn("Sauce", result)
        self.assertIn("Water", result)
        self.assertIn("Sugar", result)

    def test_empty_string_returns_empty_list(self) -> None:
        self.assertEqual(parse_ingredients(""), [])

    def test_whitespace_only_returns_empty_list(self) -> None:
        self.assertEqual(parse_ingredients("   "), [])

    def test_no_ingredient_is_lost(self) -> None:
        """
        Check that odd punctuation on a label never makes an ingredient disappear.

        A lost ingredient could be the Haram one, which would make the verdict wrong.

        Returns:
            Nothing. The test fails if any ingredient is missing or badly split.
        """
        cases: dict[str, list[str]] = {
            "Sugar), Pork, Salt": ["Sugar", "Pork", "Salt"],
            "Sugar (cane, pork": ["Sugar", "cane", "pork"],
            "Sauce (Water, Salt (Sea Salt)), Pork": ["Sauce", "Water", "Salt", "Sea Salt", "Pork"],
            "Flour [Wheat, Iron], Salt": ["Flour", "Wheat", "Iron", "Salt"],
            "Sauce {Water; Lard}; Salt": ["Sauce", "Water", "Lard", "Salt"],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_ingredients(text), expected)

    def test_percentages_are_not_ingredients(self) -> None:
        """
        Check that an amount such as "5%" isn't treated as an ingredient of its own.

        Returns:
            Nothing. The test fails if an amount is split up or listed separately.
        """
        cases: dict[str, list[str]] = {
            "Sugar (5%), Salt": ["Sugar", "Salt"],
            "Sel 1,5%, Eau": ["Sel 1,5%", "Eau"],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_ingredients(text), expected)

    def test_bare_numbers_are_kept(self) -> None:
        """
        Check that a number without a percent sign stays in the list.

        Some labels write E-numbers without the E, so "120" can mean carmine.

        Returns:
            Nothing. The test fails if the number is dropped.
        """
        self.assertEqual(parse_ingredients("Sugar, 120"), ["Sugar", "120"])


class ClassifierTest(TestCase):
    """
    Integration tests for classify().

    Seeded ingredients (from migration 0002) are available throughout.
    We additionally create HALAL test ingredients (Water, Sugar) since
    the seed data only covers Haram and Doubtful categories — any ingredient
    absent from the DB is treated as Doubtful (safe failure mode).
    """

    def setUp(self) -> None:
        # These already exist via the seed migration — fetch, don't re-create.
        self.pork_gelatin = Ingredient.objects.get(name="Pork Gelatin")  # HARAM
        self.gelatin = Ingredient.objects.get(name="Gelatin")  # DOUBTFUL
        self.natural_flavors = Ingredient.objects.get(name="Natural Flavors")  # DOUBTFUL

        # HALAL entries not in the seed data — needed for "clean product" tests.
        self.water = Ingredient.objects.create(
            name="Test-Water",
            e_number="",
            aliases=["water", "purified water", "filtered water"],
            category=Ingredient.Category.HALAL,
            reason="Water is halal.",
        )
        self.sugar = Ingredient.objects.create(
            name="Test-Sugar",
            e_number="",
            aliases=["sugar", "cane sugar", "sucrose"],
            category=Ingredient.Category.HALAL,
            reason="Plant-derived sweetener — halal.",
        )
        self.salt = Ingredient.objects.create(
            name="Test-Salt",
            e_number="",
            aliases=["salt", "sea salt", "sodium chloride"],
            category=Ingredient.Category.HALAL,
            reason="Mineral — halal.",
        )

    def test_haram_ingredient_returns_haram(self) -> None:
        result = classify("Water, Sugar, Pork Gelatin")
        self.assertEqual(result.verdict, Verdict.HARAM)
        self.assertEqual(len(result.triggers), 1)
        self.assertEqual(result.triggers[0].name, "Pork Gelatin")
        self.assertIn("pig", result.triggers[0].reason.lower())

    def test_haram_matched_via_alias(self) -> None:
        result = classify("Water, Sugar, Gelatin (Pork)")
        self.assertEqual(result.verdict, Verdict.HARAM)

    def test_haram_short_circuits_on_first_match(self) -> None:
        result = classify("Natural Flavors, Pork Gelatin, Gelatin")
        self.assertEqual(result.verdict, Verdict.HARAM)
        self.assertEqual(len(result.triggers), 1)

    def test_haram_case_insensitive(self) -> None:
        result = classify("WATER, SUGAR, PORK GELATIN")
        self.assertEqual(result.verdict, Verdict.HARAM)

    def test_doubtful_ingredient_no_cert_returns_doubtful(self) -> None:
        result = classify("Water, Sugar, Gelatin")
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)
        names = [t.name for t in result.triggers]
        self.assertIn("Gelatin", names)

    def test_multiple_doubtful_ingredients_all_reported(self) -> None:
        result = classify("Water, Gelatin, Natural Flavors, Sugar")
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)
        names = [t.name for t in result.triggers]
        self.assertIn("Gelatin", names)
        self.assertIn("Natural Flavors", names)

    def test_doubtful_triggers_include_reason_text(self) -> None:
        result = classify("Water, Gelatin")
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)
        gelatin_trigger = next(t for t in result.triggers if t.name == "Gelatin")
        self.assertTrue(len(gelatin_trigger.reason) > 10)

    def test_repeated_doubtful_ingredient_deduplicated(self) -> None:
        result = classify("Gelatin, Gelatin, Gelatin")
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)
        self.assertEqual(len(result.triggers), 1)

    def test_active_cert_overrides_doubtful(self) -> None:
        Certification.objects.create(
            brand="GoodBrand",
            certifying_body=Certification.CertifyingBody.IFANCA,
            certified=True,
        )
        result = classify("Water, Sugar, Gelatin", brand="GoodBrand")
        self.assertEqual(result.verdict, Verdict.HALAL)
        assert result.certifying_body is not None
        self.assertIn("IFANCA", result.certifying_body)

    def test_cert_match_is_case_insensitive(self) -> None:
        Certification.objects.create(
            brand="goodbrand",
            certifying_body=Certification.CertifyingBody.IFANCA,
            certified=True,
        )
        result = classify("Water, Gelatin", brand="GOODBRAND")
        self.assertEqual(result.verdict, Verdict.HALAL)

    def test_inactive_cert_does_not_override_doubtful(self) -> None:
        Certification.objects.create(
            brand="ExpiredBrand",
            certifying_body=Certification.CertifyingBody.IFANCA,
            certified=False,
        )
        result = classify("Water, Gelatin", brand="ExpiredBrand")
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)

    def test_cert_for_different_brand_does_not_apply(self) -> None:
        Certification.objects.create(
            brand="OtherBrand",
            certifying_body=Certification.CertifyingBody.IFANCA,
            certified=True,
        )
        result = classify("Water, Gelatin", brand="ThisBrand")
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)

    def test_certification_never_overrides_haram(self) -> None:
        Certification.objects.create(
            brand="CertifiedBrand",
            certifying_body=Certification.CertifyingBody.IFANCA,
            certified=True,
        )
        result = classify("Water, Pork Gelatin", brand="CertifiedBrand")
        self.assertEqual(result.verdict, Verdict.HARAM)

    def test_all_halal_ingredients_returns_halal(self) -> None:
        result = classify("Water, Sugar, Salt")
        self.assertEqual(result.verdict, Verdict.HALAL)
        self.assertEqual(result.triggers, [])
        self.assertIsNone(result.certifying_body)

    def test_empty_ingredient_text_returns_doubtful(self) -> None:
        result = classify("")
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)
        self.assertEqual(len(result.triggers), 1)
        self.assertFalse(result.triggers[0].matched)
        self.assertIn("not available", result.triggers[0].reason)

    def test_unrecognised_ingredient_returns_doubtful(self) -> None:
        result = classify("Water, Sugar, Xanthoflavorex-9000")
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)

    def test_unrecognised_ingredient_is_named_in_triggers(self) -> None:
        result = classify("Water, Sugar, Xanthoflavorex-9000")
        names = [t.name for t in result.triggers]
        self.assertIn("Xanthoflavorex-9000", names)

    def test_unrecognised_ingredient_marked_as_unmatched(self) -> None:
        result = classify("Water, Sugar, Xanthoflavorex-9000")
        unmatched = [t for t in result.triggers if not t.matched]
        self.assertEqual(len(unmatched), 1)
        self.assertIn("not yet classified", unmatched[0].reason)

    def test_unrecognised_alongside_doubtful_both_reported(self) -> None:
        result = classify("Water, Gelatin, MysteryIngredient-X")
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)
        names = [t.name for t in result.triggers]
        self.assertIn("Gelatin", names)
        self.assertIn("MysteryIngredient-X", names)

    def test_unrecognised_not_overridden_by_cert(self) -> None:
        """
        Check that a certified brand stays Doubtful when an ingredient is unknown.

        Returns:
            Nothing. The test fails if the verdict or the ingredient shown is wrong.
        """
        Certification.objects.create(
            brand="CertBrand2",
            certifying_body=Certification.CertifyingBody.JAKIM,
            certified=True,
        )
        result: ClassificationResult = classify("Water, MysteryIngredient-X", brand="CertBrand2")
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)
        self.assertIsNone(result.certifying_body)
        names: list[str] = [t.name for t in result.triggers]
        self.assertEqual(names, ["MysteryIngredient-X"])

    def test_cert_with_doubtful_and_unrecognised_reports_both(self) -> None:
        """
        Check that one unknown ingredient stops a certification from applying at all.

        Returns:
            Nothing. The test fails if the known Doubtful ingredient is left out.
        """
        Certification.objects.create(
            brand="CertBrand3",
            certifying_body=Certification.CertifyingBody.IFANCA,
            certified=True,
        )
        result: ClassificationResult = classify(
            "Water, Gelatin, MysteryIngredient-X", brand="CertBrand3"
        )
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)
        names: list[str] = [t.name for t in result.triggers]
        self.assertEqual(names, ["Gelatin", "MysteryIngredient-X"])

    def test_halal_result_has_empty_triggers(self) -> None:
        result = classify("Water, Sugar")
        self.assertIsInstance(result, ClassificationResult)
        self.assertEqual(result.triggers, [])

    def test_haram_result_trigger_is_triggered_ingredient(self) -> None:
        result = classify("Pork Gelatin")
        self.assertIsInstance(result.triggers[0], TriggeredIngredient)
        self.assertTrue(result.triggers[0].matched)

    def test_no_brand_supplied_no_cert_lookup(self) -> None:
        result = classify("Water, Gelatin", brand="")
        self.assertEqual(result.verdict, Verdict.DOUBTFUL)
        self.assertIsNone(result.certifying_body)


# =============================================================================
# Single-ingredient tests
# =============================================================================


class IngredientClassifierTest(TestCase):
    """Tests for classify_ingredient(), using only the ingredients our migrations add."""

    all_ingredients: list[Ingredient]

    def setUp(self) -> None:
        """
        Load the seeded ingredients once for each test.

        Returns:
            Nothing. The ingredients are stored on self.all_ingredients.
        """
        self.all_ingredients = list(Ingredient.objects.all())

    def assert_all(self, verdict: Verdict, tokens: list[str]) -> None:
        """
        Check that every ingredient in a list gets the same verdict.

        Parameters:
            verdict: The verdict every ingredient should get.
            tokens: The ingredients to classify, one at a time.

        Returns:
            Nothing. Each wrong ingredient is reported as its own failure.
        """
        for token in tokens:
            with self.subTest(ingredient=token):
                result: ClassificationResult = classify_ingredient(token, self.all_ingredients)
                blamed: list[str] = [t.name for t in result.triggers]
                self.assertEqual(result.verdict, verdict, f"{token!r} was blamed on {blamed}")

    def test_haram_term_inside_a_longer_word_is_not_haram(self) -> None:
        """
        Check words that only contain a Haram term by accident, like "rum" in "durum".

        Returns:
            Nothing. The test fails if any of them comes back Haram.
        """
        tokens: list[str] = [
            "vinegar",
            "riboflavin",
            "bovine",
            "durum wheat",
            "lactosérum",
            "extra virgin olive oil",
            "huile végétale",
            "origine",
            "ginger",
            "kale",
            "sale",
            "champignons",
            "graham flour",
            "porcini",
            "collard greens",
            "Erdbeeren",
        ]
        for token in tokens:
            with self.subTest(ingredient=token):
                result: ClassificationResult = classify_ingredient(token, self.all_ingredients)
                blamed: list[str] = [t.name for t in result.triggers]
                self.assertNotEqual(result.verdict, Verdict.HARAM, f"blamed on {blamed}")

    def test_haram_ingredients(self) -> None:
        """
        Check that real Haram ingredients are caught, in every language we cover.

        Returns:
            Nothing. The test fails if any of them isn't Haram.
        """
        self.assert_all(
            Verdict.HARAM,
            [
                "pork",
                "PORK",
                "smoked pork fat",
                "pork-derived gelatin",
                "hams",
                "lard",
                "bacon bits",
                "dried blood",
                "red wine",
                "wine 5%",
                "beer",
                "rum",
                "ethyl alcohol",
                "alcool éthylique",
                "aged Kentucky bourbon",
                "chocolate liqueur",
                "porcine pepsin",
                "porcine lipase",
                "pork and gelatin",
                # Label formatting stuck to the word.
                "_lardons_",
                "pork*",
                "porc10%",
                # Other languages, including German and Dutch joined words.
                "viande de porc",
                "vin blanc",
                "rhum",
                "manteca de cerdo",
                "jamón",
                "vino",
                "carne di suino",
                "Schweinegelatine",
                "Schweinefleisch",
                "varkensvlees",
            ],
        )

    def test_halal_ingredients(self) -> None:
        """
        Check that plain Halal ingredients come back Halal, in every language we cover.

        Returns:
            Nothing. The test fails if any of them isn't Halal.
        """
        self.assert_all(
            Verdict.HALAL,
            [
                "water",
                "Sugar",
                "sugar 5%",
                "_milk_",
                "almonds",
                "organic cane sugar",
                "durum wheat semolina",
                "extra virgin olive oil",
                "distilled vinegar",
                "vinaigre d'alcool",
                "soy lecithin",
                "citric acid",
                "E330",
                "blood orange",
                "chocolate liquor",
                "eau",
                "farine de blé",
                "Zucker",
                "Weizenmehl",
                "azúcar",
                "manteca de cacao",
                "acqua",
                "zout",
            ],
        )

    def test_doubtful_ingredients(self) -> None:
        """
        Check that ingredients we can't be sure about come back Doubtful.

        Returns:
            Nothing. The test fails if any of them is Halal or Haram.
        """
        self.assert_all(
            Verdict.DOUBTFUL,
            [
                "gelatin",
                "beef gelatin",
                "E471",
                "E-471",
                "e 471",
                "lecithin",
                "natural flavors",
                "red wine vinegar",
                "vinaigre de vin blanc",
                "turkey ham",
                "jambon de dinde",
                "ginger ale",
                # Bourbon vanilla is named after an island, not the drink.
                "extrait de vanille Bourbon",
                "Bourbon-Vanilleschoten",
                "manteca",
                "riboflavin",
                "Xanthoflavorex-9000",
            ],
        )

    def test_halal_word_inside_a_mixed_ingredient_is_not_halal(self) -> None:
        """
        Check that one Halal word can't make a whole mixed ingredient Halal.

        This is the most important rule here: calling something Halal by mistake is
        the worst error the app can make.

        Returns:
            Nothing. The test fails if any of them comes back Halal.
        """
        self.assert_all(
            Verdict.DOUBTFUL,
            [
                "water with chicken fat",
                "sugar and beef tallow",
                "milk protein",
                "salt cured beef",
                "soy lecithin and gelatin",
                "blood orange flavor",
            ],
        )

    def test_doubtful_reason_names_the_right_ingredient(self) -> None:
        """
        Check that the most precise ingredient is the one shown to the user.

        Returns:
            Nothing. The test fails if a different ingredient is blamed.
        """
        cases: dict[str, str] = {
            "red wine vinegar": "Wine Vinegar",
            "E-471": "Mono- and Diglycerides",
            "pork gelatin": "Pork Gelatin",
        }
        for token, expected in cases.items():
            with self.subTest(ingredient=token):
                result: ClassificationResult = classify_ingredient(token, self.all_ingredients)
                self.assertEqual([t.name for t in result.triggers], [expected])

    def test_seeded_terms_do_not_hide_haram_ones(self) -> None:
        """
        Check that no seeded Halal or Doubtful term quietly contains a Haram one.

        A longer term beats a shorter one inside it, so an alias like "porcine
        pepsin" on a Doubtful ingredient would stop "porcine" from being Haram.

        Returns:
            Nothing. The test fails if a term does this without being approved below.
        """
        approved: set[str] = {
            "Wine Vinegar",  # Scholars disagree about it.
            "Turkey, Chicken or Beef Ham",  # Not pork.
            "Ginger Ale and Root Beer",  # Soft drinks, not alcohol.
            "Cocoa",  # "Chocolate liquor" is ground cocoa beans.
            "Orange",  # "Blood orange" is a fruit.
            "Vanilla Extract",  # "Bourbon vanilla" is a kind of vanilla bean.
        }
        haram: list[Ingredient] = [
            i for i in self.all_ingredients if i.category == Ingredient.Category.HARAM
        ]
        for ingredient in self.all_ingredients:
            if ingredient.category == Ingredient.Category.HARAM or ingredient.name in approved:
                continue
            for term in [ingredient.name, *ingredient.aliases]:
                with self.subTest(ingredient=ingredient.name, term=term):
                    # Checking against Haram ingredients alone shows what the term hides.
                    result: ClassificationResult = classify_ingredient(term, haram)
                    self.assertNotEqual(result.verdict, Verdict.HARAM)


class SeededProductTest(TestCase):
    """Tests for whole products, using only the ingredients our migrations add."""

    def test_verdict_for_whole_labels(self) -> None:
        """
        Check the verdict for complete labels, including ones that used to be wrong.

        Returns:
            Nothing. The test fails if any label gets a different verdict.
        """
        cases: dict[str, Verdict] = {
            "Water, Sugar, Salt": Verdict.HALAL,
            "100% Durum Wheat Semolina, Water.": Verdict.HALAL,
            "White distilled vinegar (diluted with water to 5% acidity)": Verdict.DOUBTFUL,
            "Water, Sugar, Gelatin": Verdict.DOUBTFUL,
            "Sugar), Pork, Salt": Verdict.HARAM,
            "Sugar (cane, pork": Verdict.HARAM,
            "Sucre, eau, viande de porc": Verdict.HARAM,
            "5%": Verdict.DOUBTFUL,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(classify(text).verdict, expected)

    def test_single_ingredient_named_in_the_product_is_halal(self) -> None:
        """
        Check that a plain product such as a bag of sugar can still be Halal.

        The name and the label may use different languages or plurals.

        Returns:
            Nothing. The test fails if any of these products isn't Halal.
        """
        products: list[tuple[str, str]] = [
            ("Granulated Sugar", "Sugar."),
            ("Raw Almonds", "almonds"),
            ("Miel de lavande", "Miel 100%"),
            ("Extra Virgin Olive Oil", "Organic extra virgin olive oil"),
            ("Zwiebeln", "Onion"),
        ]
        for name, text in products:
            with self.subTest(name=name, text=text):
                result: ClassificationResult = classify(text, product_name=name)
                self.assertEqual(result.verdict, Verdict.HALAL)
                self.assertEqual(result.triggers, [])

    def test_single_ingredient_not_named_in_the_product_is_doubtful(self) -> None:
        """
        Check that a label with one unexpected ingredient is treated as incomplete.

        These are real products. The candy contains gelatin that its data leaves out.

        Returns:
            Nothing. The test fails if any of them comes back Halal.
        """
        products: list[tuple[str, str]] = [
            ("Haribo Starmix", "glucose syrup"),
            ("Strong Extra Mature Cheddar", "cow's milk."),
            ("Saint-Bertin French Lager", "barley"),
            ("Chicken Broth", "wheat"),
            ("Haribo Starmix", "glucose syrup, Glucose Syrup"),
            # With no name there is nothing to compare the ingredient with.
            ("", "sugar"),
        ]
        for name, text in products:
            with self.subTest(name=name, text=text):
                result: ClassificationResult = classify(text, product_name=name)
                self.assertEqual(result.verdict, Verdict.DOUBTFUL)

    def test_incomplete_label_explains_itself(self) -> None:
        """
        Check that the user sees the ingredient and why it wasn't enough.

        Returns:
            Nothing. The test fails if the ingredient or the reason is missing.
        """
        result: ClassificationResult = classify("glucose syrup", product_name="Haribo Starmix")
        self.assertEqual([t.name for t in result.triggers], ["glucose syrup"])
        self.assertIn("only one ingredient", result.triggers[0].reason)
        self.assertFalse(result.triggers[0].matched)

    def test_certification_does_not_override_an_incomplete_label(self) -> None:
        """
        Check that a certified brand stays Doubtful when its label looks incomplete.

        A certification only counts when every ingredient is known.

        Returns:
            Nothing. The test fails if a certification makes either product Halal.
        """
        Certification.objects.create(
            brand="CertBrand",
            certifying_body=Certification.CertifyingBody.IFANCA,
            certified=True,
        )
        for text in ["glucose syrup", "gelatin"]:
            with self.subTest(text=text):
                result: ClassificationResult = classify(
                    text, brand="CertBrand", product_name="Gummy Mix"
                )
                self.assertEqual(result.verdict, Verdict.DOUBTFUL)
                self.assertIsNone(result.certifying_body)

    def test_single_haram_ingredient_is_still_haram(self) -> None:
        """
        Check that the incomplete label rule never softens a Haram verdict.

        Returns:
            Nothing. The test fails if the product isn't Haram.
        """
        result: ClassificationResult = classify("pork", product_name="Crispy Snack")
        self.assertEqual(result.verdict, Verdict.HARAM)


# =============================================================================
# Product API integration tests
# =============================================================================


class ProductLookupAPITest(TestCase):
    """Integration tests for GET /api/products/{barcode}/"""

    client: APIClient

    def setUp(self) -> None:
        self.client = APIClient()
        # Halal ingredients for the test product
        Ingredient.objects.create(
            name="API-Water",
            aliases=["water"],
            category=Ingredient.Category.HALAL,
            reason="Halal.",
        )
        Ingredient.objects.create(
            name="API-Sugar",
            aliases=["sugar"],
            category=Ingredient.Category.HALAL,
            reason="Halal.",
        )
        self.product = Product.objects.create(
            barcode="012345678905",
            name="Clean Test Product",
            brand="SafeBrand",
            ingredients_text="Water, Sugar",
        )
        self.haram_product = Product.objects.create(
            barcode="012345678912",
            name="Haram Test Product",
            brand="HaramBrand",
            ingredients_text="Water, Lard",
        )

    def test_valid_barcode_returns_200_with_verdict(self) -> None:
        response = self.client.get("/api/products/012345678905/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("verdict", response.data)
        self.assertIn("barcode", response.data)
        self.assertIn("triggers", response.data)

    def test_verdict_correct_for_halal_product(self) -> None:
        response = self.client.get("/api/products/012345678905/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["verdict"], "halal")

    def test_verdict_correct_for_haram_product(self) -> None:
        response = self.client.get("/api/products/012345678912/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["verdict"], "haram")
        self.assertEqual(len(response.data["triggers"]), 1)
        self.assertEqual(response.data["triggers"][0]["name"], "Lard")

    def test_durum_wheat_is_not_reported_as_liquor(self) -> None:
        """
        Check through the API that "durum" isn't mistaken for "rum".

        Returns:
            Nothing. The test fails if the product comes back Haram.
        """
        Product.objects.create(
            barcode="0804271112475",
            name="Durum Wheat Pasta",
            ingredients_text="100% Durum Wheat Semolina, Water.",
        )
        response: Response = self.client.get("/api/products/0804271112475/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["verdict"], "halal")
        self.assertEqual(response.data["triggers"], [])

    def test_incomplete_label_is_doubtful(self) -> None:
        """
        Check through the API that the product's name is used to spot missing ingredients.

        Returns:
            Nothing. The test fails if either product gets the wrong verdict.
        """
        products: list[tuple[str, str, str, str]] = [
            ("5012035972035", "Haribo Starmix", "glucose syrup", "doubtful"),
            ("0085239363195", "Granulated Sugar", "Sugar.", "halal"),
        ]
        for barcode, name, text, expected in products:
            with self.subTest(name=name):
                Product.objects.create(barcode=barcode, name=name, ingredients_text=text)
                response: Response = self.client.get(f"/api/products/{barcode}/")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data["verdict"], expected)

    # ---- Input validation: barcode format ----

    def test_letters_in_barcode_returns_400(self) -> None:
        response = self.client.get("/api/products/ABCDEF123456/")
        self.assertEqual(response.status_code, 400)

    def test_barcode_too_short_returns_400(self) -> None:
        response = self.client.get("/api/products/123/")
        self.assertEqual(response.status_code, 400)

    def test_barcode_too_long_returns_400(self) -> None:
        response = self.client.get("/api/products/123456789012345/")
        self.assertEqual(response.status_code, 400)

    def test_barcode_with_special_chars_returns_400(self) -> None:
        response = self.client.get("/api/products/0123-5678-9012/")
        self.assertEqual(response.status_code, 400)

    def test_400_response_contains_no_internal_details(self) -> None:
        response = self.client.get("/api/products/INVALID/")
        self.assertEqual(response.status_code, 400)
        body = response.content.decode()
        self.assertNotIn("Traceback", body)
        self.assertNotIn("DoesNotExist", body)
        self.assertNotIn("models.py", body)
        self.assertNotIn("settings", body)

    def test_missing_product_returns_404(self) -> None:
        response = self.client.get("/api/products/999999999999/")
        self.assertEqual(response.status_code, 404)

    def test_404_response_is_generic(self) -> None:
        response = self.client.get("/api/products/999999999999/")
        body = response.content.decode()
        self.assertNotIn("DoesNotExist", body)
        self.assertNotIn("Traceback", body)
        self.assertNotIn("models.py", body)
        self.assertEqual(response.data["error"], "Product not found.")

    # ---- Throttle enforcement ----

    def test_product_lookup_throttle_returns_429_for_anon(self) -> None:
        # Override to a very low rate to confirm 429 is actually returned.
        base: dict[str, object] = dict(django_settings.REST_FRAMEWORK)
        rates: dict[str, str] = cast(dict[str, str], base["DEFAULT_THROTTLE_RATES"])
        base["DEFAULT_THROTTLE_RATES"] = {
            **rates,
            "product_lookup_anon": "3/minute",
        }
        cache.clear()
        with self.settings(REST_FRAMEWORK=base):
            cache.clear()
            for _ in range(3):
                self.client.get("/api/products/012345678905/")
            response = self.client.get("/api/products/012345678905/")
        self.assertEqual(response.status_code, 429)

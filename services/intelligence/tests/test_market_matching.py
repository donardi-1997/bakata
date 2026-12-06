import unittest

from intelligence.market_matching import CONFIRMED, PROBABLE, REJECTED, match, measures, tokens


class MatchingTests(unittest.TestCase):
    def test_gtin_decides_before_text(self):
        self.assertEqual(match("x", "y", candidate_gtin="07702004003508", listing_gtin="07702004003508").state, CONFIRMED)
        self.assertEqual(match("Termo 500 ml", "Termo 500 ml", candidate_gtin="07702004003508",
                               listing_gtin="04006381333931").state, REJECTED)

    def test_probable_requires_coverage_and_no_conflict(self):
        m = match("Botella térmica acero inoxidable 500 ml", "Botella Termica Acero Inoxidable 500ml Negra")
        self.assertEqual(m.state, PROBABLE)
        self.assertLess(m.score, 1.0)

    def test_measured_attribute_conflict_rejects_similar_products(self):
        m = match("Botella térmica acero inoxidable 500 ml", "Botella térmica acero inoxidable 1 L")
        self.assertEqual((m.state, m.reasons), (REJECTED, ("attribute_conflict:volume",)))
        # Within 10% is the same size class (rounding between stores); beyond it conflicts.
        self.assertNotIn("attribute_conflict:length", match("Organizador 30 cm", "Organizador 31 cm").reasons)
        self.assertIn("attribute_conflict:length", match("Organizador 30 cm", "Organizador 40 cm").reasons)
        self.assertEqual(measures("1,5 L y 1500ml")["volume"], {1500.0})

    def test_multiple_measures_match_one_to_one(self):
        result = match("Producto 100 ml 120 ml", "Producto 112 ml 121 ml")
        self.assertEqual(result.state, REJECTED)
        self.assertIn("attribute_conflict:volume", result.reasons)

    def test_unobserved_variant_dimensions_and_pack_spellings_are_rejected(self):
        candidate = "Termo acero 500 ml"
        for title in ("Termo acero 500 ml 2 piezas",
                      "Termo acero 500 ml 2-pack",
                      "Termo acero 500 ml pack x 2",
                      "Termo acero 500 ml pack de 2",
                      "Termo acero 500 ml packs de 2",
                      "Termo acero 500 ml set de 2",
                      "Termo acero 500 ml kit de 2",
                      "Termo acero 500 ml combo x 2",
                      "Termo acero 500 ml 1 pieza",
                      "Termo acero 500 ml 1 L"):
            with self.subTest(title=title):
                self.assertEqual(match(candidate, title).state, REJECTED)
        self.assertEqual(match("Termo acero 500 ml 10 piezas",
                               "Termo acero 500 ml 11 piezas").state, REJECTED)
        self.assertEqual(match("Termo acero 500 ml 10 piezas",
                               "Termo acero 500 ml").state, REJECTED)
        self.assertEqual(match("Termo acero 500 ml kit",
                               "Termo acero 500 ml").state, REJECTED)
        for title in ("Termo acero 2 x 500 ml", "Termo acero 2x500ml",
                      "Termo acero 500 ml x 2"):
            with self.subTest(multiplier=title):
                self.assertEqual(measures(title)["count"], {2.0})
                self.assertEqual(match(title, "Termo acero 500 ml").state, REJECTED)
        self.assertEqual(match("Termo acero 2x500ml", "Termo acero 2 x 500 ml").state,
                         PROBABLE)
        self.assertEqual(match("Termo acero 2x500ml", "Termo acero 500 ml x 2").state,
                         PROBABLE)
        self.assertEqual(match("Product 500 ml pack", "Product pack 500 ml").state,
                         PROBABLE)
        self.assertNotIn("count", measures("Product pack 500 ml"))
        self.assertEqual(match("Product 1.5 L pack", "Product pack 1.5 L").state,
                         PROBABLE)
        self.assertNotIn("count", measures("Product pack 1.5 L"))
        self.assertNotIn("count", measures("Product 1.5 L x 500 ml"))
        for title, expected in (("2-pack", 2.0), ("pack x 2", 2.0),
                                ("pack de 2", 2.0), ("packs de 2", 2.0),
                                ("2 units", 2.0),
                                ("set de 2", 2.0), ("kit de 2", 2.0),
                                ("combo x 2", 2.0), ("2 unidades", 2.0),
                                ("1 pieza", 1.0)):
            with self.subTest(pack=title):
                self.assertEqual(measures(title)["count"], {expected})
        self.assertEqual(measures("1.000 piezas")["count"], {1000.0})
        self.assertEqual(measures("1,000 pieces")["count"], {1000.0})
        self.assertEqual(match("Termo 1.000 piezas", "Termo 1 pieza").state, REJECTED)
        self.assertEqual(match("Termo 9007199254740992 pieces",
                               "Termo 9007199254740993 pieces").state, REJECTED)
        self.assertEqual(match("Termo 1,5 piezas", "Termo 1 pieza").reasons,
                         ("invalid_count",))
        # Missing measurements cannot be compared as the known catalog variant.
        self.assertEqual(match(candidate, "Termo acero").state, REJECTED)

    def test_brand_conflict_and_generic_brand(self):
        self.assertEqual(match("Termo Imusa 500 ml", "Termo 500 ml", candidate_brand="Imusa",
                               listing_brand="Thermos").state, REJECTED)
        self.assertNotEqual(match("Termo acero 500 ml", "Termo acero 500 ml", candidate_brand="Genérico",
                                  listing_brand="Thermos").reasons, ("brand_conflict",))

    def test_similar_category_is_not_equivalent(self):
        m = match("Organizador modular para cajón", "Organizador de zapatos colgante")
        self.assertEqual(m.state, REJECTED)
        self.assertTrue(any(r in ("similar_not_equivalent", "insufficient_similarity") for r in m.reasons))

    def test_defining_word_missing_is_rejected(self):
        # Regression from the first live run: a wall mirror matched a makeup mirror.
        self.assertEqual(match("Espejo de maquillaje con luz LED", "Espejo Circular Dallas, con Luz Led").state, REJECTED)
        self.assertEqual(match("Espejo de maquillaje con luz LED",
                               "ESPEJO DE MAQUILLAJE RECARGABLE LUZ LED 3 TONOS PARA CARRO").state, PROBABLE)

    def test_normalization(self):
        self.assertEqual(tokens("📱✨TERMO Botella + Soporte IMÁN para celular"),
                         ["termo", "botella", "soporte", "iman", "celular"])


if __name__ == "__main__":
    unittest.main()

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

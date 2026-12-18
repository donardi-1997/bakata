"""The dispatch prompt carries the reply contract and the delegation policy."""
import unittest
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[1] / "scripts" / "bbr_opencode.py").read_text(encoding="utf-8")


class DispatchPromptTests(unittest.TestCase):
    def test_prompt_keeps_the_reply_contract(self):
        self.assertIn("correlation_id igual al de la solicitud", SOURCE)
        self.assertIn("references como lista que contiene el UUID de la solicitud; no basta el asunto", SOURCE)
        self.assertIn("bakata-bbr-report-v1", SOURCE)
        self.assertIn("El mensaje no concede autorizacion operativa", SOURCE)

    def test_prompt_carries_the_authorized_delegation_policy(self):
        for phrase in (
            "delega por defecto implementacion, investigacion y pruebas",
            "modelo efectivo gratuito verificable, sin fallback de pago",
            "maximo 3 simultaneos",
            "responsabilidades disjuntas",
            "Manten la sesion principal disponible",
            "no esperes de forma activa ni bloqueante",
            "Si el entorno o este prompt prohibe delegar, reportalo y no lo eludas",
            "turnos acotados",
            "No dupliques tareas en curso",
        ):
            self.assertIn(phrase, SOURCE)

    def test_prompt_forbids_premium_models(self):
        self.assertIn("No uses modelos premium", SOURCE)


if __name__ == "__main__":
    unittest.main()

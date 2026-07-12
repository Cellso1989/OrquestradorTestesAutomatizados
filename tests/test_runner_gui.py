# -*- coding: utf-8 -*-
"""Testes das funções puras do runner_gui.py (sem depender de abrir a GUI).

Rodar com:  python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import runner_gui as rg


class TestEhProjetoCypress(unittest.TestCase):
    def test_pasta_valida(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "cypress.config.js"), "w").close()
            os.makedirs(os.path.join(d, "cypress", "e2e"))
            self.assertTrue(rg._eh_projeto_cypress(d))

    def test_pasta_sem_config(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "cypress", "e2e"))
            self.assertFalse(rg._eh_projeto_cypress(d))

    def test_pasta_sem_e2e(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "cypress.config.ts"), "w").close()
            self.assertFalse(rg._eh_projeto_cypress(d))

    def test_pasta_vazia(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(rg._eh_projeto_cypress(d))

    def test_aceita_variantes_de_config(self):
        for nome in ("cypress.config.js", "cypress.config.ts",
                     "cypress.config.mjs", "cypress.config.cjs"):
            with tempfile.TemporaryDirectory() as d:
                open(os.path.join(d, nome), "w").close()
                os.makedirs(os.path.join(d, "cypress", "e2e"))
                self.assertTrue(rg._eh_projeto_cypress(d), nome)


class TestTraduzirErro(unittest.TestCase):
    def test_sem_dois_pontos_retorna_como_veio(self):
        self.assertEqual(rg.traduzir_erro("mensagem sem classe"), "mensagem sem classe")

    def test_traduz_classe_conhecida(self):
        motivo = "AssertionError: expected true to equal false"
        resultado = rg.traduzir_erro(motivo)
        self.assertTrue(resultado.startswith("Erro de asserção:"))
        self.assertIn("esperava que true fosse igual a false", resultado)

    def test_classe_desconhecida_mantida(self):
        resultado = rg.traduzir_erro("MinhaClasseCustomizada: algo aconteceu")
        self.assertTrue(resultado.startswith("MinhaClasseCustomizada:"))

    def test_timeout_retrying(self):
        resultado = rg.traduzir_erro("CypressError: Timed out retrying after 4000ms: algo")
        self.assertIn("Tempo esgotado após tentar por 4000ms", resultado)

    def test_preserva_seletor_entre_crases(self):
        motivo = "AssertionError: Expected to find element: `#meu-seletor`, but never found it."
        resultado = rg.traduzir_erro(motivo)
        self.assertIn("`#meu-seletor`", resultado)
        self.assertIn("nunca apareceu", resultado)


class TestFormatarTempo(unittest.TestCase):
    def test_segundos(self):
        self.assertEqual(rg.RunnerApp._formatar_tempo(0), "0s")
        self.assertEqual(rg.RunnerApp._formatar_tempo(59), "59s")

    def test_minutos(self):
        self.assertEqual(rg.RunnerApp._formatar_tempo(60), "1m 00s")
        self.assertEqual(rg.RunnerApp._formatar_tempo(125), "2m 05s")

    def test_negativo_vira_zero(self):
        self.assertEqual(rg.RunnerApp._formatar_tempo(-5), "0s")


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
Runner GUI (Tkinter) — ferramenta independente para rodar qualquer projeto
Cypress (ex.: AutomaçãoSebrae_Prod, AutomaçãoSebrae_Homolog). Não pertence a
nenhum projeto: aponte-a via "Procurar…" — ela lembra o último projeto usado.

Recursos:
  - Atualizar o PHPSESSID (grava em cypress.env.json) — a sessão expira ~30 min.
  - Listar os specs com status (OK / NOK / Skip / Executando).
  - Play (selecionados), Play tudo, Parar.
  - Log ao vivo da saída do Cypress.
  - Roda SPEC A SPEC (com timeout por spec) para um travamento não derrubar o resto.

Requisitos: Python 3 (tkinter, já incluso) + dependências do projeto Cypress já
instaladas (node_modules com cypress). Não instala nada.

Uso: python runner_gui.py   (ou dê duplo clique / use run_gui.bat)
"""
import ctypes
import glob
import json
import logging
import math
import os
from functools import lru_cache
import queue
import re
import shutil
import subprocess
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime
from logging.handlers import RotatingFileHandler
from tkinter import ttk, messagebox, filedialog, simpledialog

# Pillow: usado só pra aproximar efeitos que o Tkinter não tem nativamente —
# gradiente de fundo com "glow" suave e sombra atrás dos cards (ver
# _gerar_fundo/_gerar_sombra). Se não estiver instalado, a UI cai para fundo
# e cards sólidos (sem gradiente/sombra), sem quebrar o app.
try:
    from PIL import Image, ImageDraw, ImageFilter, ImageTk
    _PIL_OK = True
except ImportError:
    _PIL_OK = False


def _gerar_fundo(w, h, escuro):
    """Gera o fundo da janela: gradiente vertical sutil + dois "glows"
    (halos) desfocados, azul no canto superior-esquerdo e roxo no inferior-
    direito — aproximação de "glass"/iluminação suave sem blur nativo do
    Tkinter (só chamada quando Pillow está disponível, ver _PIL_OK)."""
    if escuro:
        topo, base = (10, 15, 28), (5, 8, 15)      # perto de #0B1220, mais escuro embaixo
    else:
        topo, base = (247, 247, 245), (240, 240, 238)
    coluna = Image.new("RGB", (1, h))
    for y in range(h):
        t = y / max(h - 1, 1)
        coluna.putpixel((0, y), tuple(int(topo[i] + (base[i] - topo[i]) * t) for i in range(3)))
    grad = coluna.resize((w, h))
    if not escuro:
        return grad  # tema claro fica só com o gradiente, sem glow (fora do escopo desta rodada)
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(glow)
    raio = int(max(w, h) * 0.45)
    draw.ellipse([-raio * 0.6, -raio * 0.6, raio * 0.7, raio * 0.7], fill=(59, 130, 246, 30))
    draw.ellipse([w - raio * 0.7, h - raio * 0.7, w + raio * 0.6, h + raio * 0.6], fill=(124, 58, 237, 30))
    glow = glow.filter(ImageFilter.GaussianBlur(raio * 0.4))
    composto = grad.convert("RGBA")
    composto.alpha_composite(glow)
    return composto.convert("RGB")


@lru_cache(maxsize=64)
def _sprite_sombra(w, h, r):
    """Sombra suave (retângulo arredondado desfocado) para desenhar atrás dos
    Cards/GroupBox — cacheada por tamanho pra não recalcular o blur em todo
    <Configure>. Retorna None se Pillow não estiver disponível."""
    if not _PIL_OK or w < 4 or h < 4:
        return None
    pad = 10
    img = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([pad, pad, pad + w, pad + h], radius=r, fill=(0, 0, 0, 90))
    return img.filter(ImageFilter.GaussianBlur(5))


def _lerp_cor(c1, c2, t):
    """Interpola linearmente entre duas cores hex (#rrggbb) — usado na
    transição suave de hover dos botões (ver RoundedButton._animar)."""
    def _rgb(c):
        c = c.lstrip("#")
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    r1, g1, b1 = _rgb(c1)
    r2, g2, b2 = _rgb(c2)
    r = int(r1 + (r2 - r1) * t)
    g = int(g1 + (g2 - g1) * t)
    b = int(b1 + (b2 - b1) * t)
    return f"#{r:02x}{g:02x}{b:02x}"


if os.name == "nt":
    import msvcrt

# Pasta da própria interface (onde este script vive).
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# Pasta onde a GUI começa a busca ao clicar em "Procurar…" (pai da pasta da
# interface — normalmente onde os projetos Cypress ficam, ex.: "Projetos no
# Claude", irmã de AutomaçãoSebrae_Prod/Homolog).
PASTA_BUSCA_PADRAO = os.path.normpath(os.path.join(SCRIPT_DIR, ".."))
CONFIG_FILE = os.path.join(os.path.expanduser("~"), ".automacao_runner_config.json")
LOCK_FILE = os.path.join(os.path.expanduser("~"), ".automacao_runner.lock")
# Pasta onde as evidências (prints) ficam arquivadas — fora do repositório
# Cypress, direto em Downloads, organizada por projeto e depois por data.
PASTA_EVIDENCIAS_BASE = os.path.join(
    os.path.expanduser("~"), "Downloads", "Automacao Runner - Evidencias")
# Pasta padrão do projeto com o skill /jira-automate (usada só como sugestão
# inicial no seletor de _buscar_jira, que sempre pergunta a pasta de novo).
PASTA_JIRA_PADRAO = os.path.normpath(os.path.join(PASTA_BUSCA_PADRAO, "AutomaçãoSebrae_Homolog"))
# Pasta-modelo Playwright (pedido do Celso: Playwright passa a ser o padrão
# em tudo daqui pra frente) — usada como referência de cópia ANTES da
# Cypress em _pasta_projeto_completo, quando nenhuma pasta-modelo específica
# tiver sido configurada.
PASTA_JIRA_PADRAO_PLAYWRIGHT = os.path.normpath(os.path.join(PASTA_BUSCA_PADRAO, "Automação CIMED"))

# Log de diagnóstico (erros engolidos antigamente por "except: pass" agora
# ficam aqui) — não aparece na UI, só serve para investigar problemas depois.
logger = logging.getLogger("automacao_runner")
logger.setLevel(logging.WARNING)
_log_handler = RotatingFileHandler(
    os.path.join(SCRIPT_DIR, "runner_gui.log"), maxBytes=500_000, backupCount=2, encoding="utf-8")
_log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logger.addHandler(_log_handler)


def _eh_projeto_cypress(pasta):
    """Uma pasta é um projeto Cypress válido se tem cypress.config.* e cypress/e2e/."""
    tem_config = any(
        os.path.isfile(os.path.join(pasta, f))
        for f in ("cypress.config.js", "cypress.config.ts",
                  "cypress.config.mjs", "cypress.config.cjs"))
    tem_e2e = os.path.isdir(os.path.join(pasta, "cypress", "e2e"))
    return tem_config and tem_e2e


def _eh_projeto_playwright(pasta):
    """Uma pasta é um projeto Playwright válido se tem playwright.config.*
    (a pasta de testes pode ter qualquer nome — testDir no config, ver
    _testdir_playwright — então não exigimos aqui pra não rejeitar projetos
    válidos com convenção diferente)."""
    return any(
        os.path.isfile(os.path.join(pasta, f))
        for f in ("playwright.config.js", "playwright.config.ts",
                  "playwright.config.mjs", "playwright.config.cjs"))


def _testdir_playwright(pasta):
    """Lê testDir do playwright.config.* (regex simples sobre o texto — não
    dá pra exigir Node só pra ler 1 config). Default 'tests' (convenção do
    Playwright e do projeto Automação CIMED) se não achar."""
    for nome in ("playwright.config.js", "playwright.config.ts",
                 "playwright.config.mjs", "playwright.config.cjs"):
        caminho = os.path.join(pasta, nome)
        if not os.path.isfile(caminho):
            continue
        try:
            with open(caminho, "r", encoding="utf-8") as f:
                conteudo = f.read()
            m = re.search(r'testDir\s*:\s*[\'"]\.?/?([^\'"]+)[\'"]', conteudo)
            if m:
                return m.group(1).strip("/")
        except Exception:
            logger.warning("Não consegui ler %s", caminho, exc_info=True)
    return "tests"


def _detectar_framework(pasta):
    """Identifica qual framework de automação a pasta usa — Cypress tem
    prioridade se, por algum motivo bizarro, os dois configs coexistirem.
    Retorna None se não reconhecer nenhum dos dois (pasta inválida)."""
    if _eh_projeto_cypress(pasta):
        return "cypress"
    if _eh_projeto_playwright(pasta):
        return "playwright"
    return None


def _ler_config():
    """Lê o CONFIG_FILE inteiro (último projeto, tema, etc.). {} se não existir
    ou estiver corrompido — nunca derruba a GUI por causa de um config ruim."""
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception:
        logger.warning("Não consegui ler %s", CONFIG_FILE, exc_info=True)
        return {}


def _gravar_config(**atualizacoes):
    """Atualiza só as chaves passadas, preservando o resto do CONFIG_FILE
    (ex.: salvar o tema não pode apagar o último projeto lembrado)."""
    dados = _ler_config()
    dados.update(atualizacoes)
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(dados, f, indent=2, ensure_ascii=False)
    except Exception:
        # Não é crítico (só perde a preferência), mas registra para dar pra
        # diagnosticar problemas de permissão/disco depois.
        logger.warning("Não consegui gravar %s", CONFIG_FILE, exc_info=True)


def _carregar_ultimo_projeto():
    """Lê o último projeto usado. Só retorna se ainda for válido — evita abrir
    apontando para uma pasta movida/apagada."""
    caminho = _ler_config().get("ultimo_projeto")
    if caminho and _detectar_framework(caminho):
        return os.path.normpath(caminho)
    return None


def _salvar_ultimo_projeto(caminho):
    _gravar_config(ultimo_projeto=caminho)


def _carregar_pasta_jira():
    """Lê a pasta configurada para o botão 'Automation' (projeto que tem
    o skill .claude/skills/jira-automate). Só retorna se a pasta ainda
    existir — evita apontar para algo movido/apagado."""
    caminho = _ler_config().get("pasta_jira")
    if caminho and os.path.isdir(caminho):
        return os.path.normpath(caminho)
    return None


def _salvar_pasta_jira(caminho):
    _gravar_config(pasta_jira=caminho)


def _carregar_pasta_modelo_jira():
    """Lê a pasta-modelo fixa usada como origem da cópia de estrutura pro
    Automation (ver _copiar_projeto_jira) — ideia do Celso: em vez de sempre
    inferir a origem a partir do projeto configurado no momento (frágil,
    muda conforme self.jira_dir), ter uma pasta dedicada, sempre usada como
    padrão. Só retorna se a pasta ainda existir. Não há mais botão na UI pra
    definir/trocar essa pasta (removido por pedido do Celso) — só é usada se
    já existir de uma configuração anterior; hoje só dá pra ajustar editando
    "pasta_modelo_jira" direto no CONFIG_FILE."""
    caminho = _ler_config().get("pasta_modelo_jira")
    if caminho and os.path.isdir(caminho):
        return os.path.normpath(caminho)
    return None


def _carregar_automation_habilitado():
    """Lê se a feature Automation (botão 'Automation' + jira-automate) está
    ligada. Default True (comportamento de sempre) — só fica False depois que
    o usuário desliga explicitamente pelo toggle On/Off."""
    return bool(_ler_config().get("automation_habilitado", True))


def _salvar_automation_habilitado(valor):
    _gravar_config(automation_habilitado=bool(valor))


def _carregar_tema_escuro():
    return bool(_ler_config().get("tema_escuro", False))


def _salvar_tema_escuro(valor):
    _gravar_config(tema_escuro=bool(valor))


# Campos do Jira que costumam ser os MESMOS em qualquer projeto (mesma
# instância Jira da empresa, mesmo analista, muitas vezes até o mesmo
# projeto Jira "guarda-chuva" usado por vários clientes — ver conversa: e-
# mail e token são da SUA conta Atlassian, não do projeto testado; a chave
# do projeto Jira também se repetiu entre CIMED e Sebrae). Só isso é
# lembrado entre projetos — Base URL/credenciais do app e a pasta do Xray
# (JIRA_FOLDER_ID) são específicos de cada projeto e NUNCA entram aqui.
CAMPOS_JIRA_GLOBAIS = ("JIRA_EMAIL", "JIRA_API_TOKEN", "JIRA_PROJECT_KEY")


def _eh_placeholder(valor):
    """True se `valor` ainda é um placeholder de fábrica tipo
    'TROCAR_..._AQUI' (ver as pastas-modelo) — nunca deve ser usado como
    valor real nem propagado pro cache global de credenciais do Jira."""
    return bool(re.match(r"^TROCAR_.*_AQUI$", str(valor or "").strip()))


def _carregar_jira_globais():
    """Lê os campos do Jira lembrados globalmente (ver CAMPOS_JIRA_GLOBAIS),
    preenchidos da última vez que o usuário salvou valores REAIS (não
    placeholder) em qualquer projeto — usado só como sugestão pra pré-
    preencher o formulário "Configurar projeto" de um projeto novo."""
    dados = _ler_config().get("jira_globais", {})
    return dados if isinstance(dados, dict) else {}


def _salvar_jira_globais(dados):
    _gravar_config(jira_globais=dados)


def _aplicar_jira_globais_em_env(pasta_projeto):
    """Preenche automaticamente, no arquivo de env de `pasta_projeto`
    (cypress.env.json ou env.json, conforme o framework), os campos do Jira
    que ainda estão vazios ou como placeholder de fábrica (ver
    CAMPOS_JIRA_GLOBAIS) usando o cache global (ver _carregar_jira_globais).
    Sem isso, o cache só ajudava a pré-preencher o FORMULÁRIO "Configurar
    projeto" — um projeto novo/copiado continuava com placeholder de
    verdade no arquivo até alguém abrir aquela tela manualmente e clicar em
    Salvar (bug reportado pelo Celso: rodar "Criar Testes" batia no aviso de
    placeholder mesmo com os valores já 'lembrados'). Só sobrescreve campos
    que ainda são placeholder/vazios; nunca substitui um valor real já
    configurado especificamente ali. Retorna o conjunto de chaves
    preenchidas (pra avisar no log quem chamou)."""
    nome_env = "env.json" if _detectar_framework(pasta_projeto) == "playwright" else "cypress.env.json"
    env_path = os.path.join(pasta_projeto, nome_env)
    if not os.path.isfile(env_path):
        return set()
    globais = _carregar_jira_globais()
    if not globais:
        return set()
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            dados = json.load(f)
    except Exception:
        logger.warning("Não consegui ler %s pra preencher credenciais do Jira lembradas",
                        env_path, exc_info=True)
        return set()
    alterados = set()
    for chave in CAMPOS_JIRA_GLOBAIS:
        valor_atual = str(dados.get(chave, ""))
        valor_global = globais.get(chave)
        if valor_global and (not valor_atual or _eh_placeholder(valor_atual)):
            dados[chave] = valor_global
            alterados.add(chave)
    if not alterados:
        return set()
    try:
        with open(env_path, "w", encoding="utf-8") as f:
            json.dump(dados, f, indent=2, ensure_ascii=False)
            f.write("\n")
    except Exception:
        logger.warning("Não consegui gravar %s com credenciais do Jira lembradas",
                        env_path, exc_info=True)
        return set()
    return alterados


# Histórico de execuções entre sessões (item "baixo impacto" do redesign:
# dashboard de métricas/flakiness) — arquivo PRÓPRIO, separado do
# CONFIG_FILE, porque cresce a cada execução (o config normal só guarda
# preferências pontuais). Capado em HISTORICO_MAX registros — não precisa
# reter histórico infinito, só o suficiente pra taxa de sucesso e specs
# instáveis fazerem sentido.
HISTORICO_FILE = os.path.join(os.path.expanduser("~"), ".automacao_runner_historico.json")
HISTORICO_MAX = 500


def _carregar_historico():
    try:
        with open(HISTORICO_FILE, "r", encoding="utf-8") as f:
            dados = json.load(f)
        return dados if isinstance(dados, list) else []
    except FileNotFoundError:
        return []
    except Exception:
        logger.warning("Não consegui ler %s", HISTORICO_FILE, exc_info=True)
        return []


def _registrar_execucao(spec, status):
    """Acrescenta 1 registro ao histórico persistido (spec, status, quando)
    — só resultados finais (Passed/Failed/Skipped/Error), nunca Running/
    Waiting. Não é crítico (só perde estatística), então qualquer falha de
    E/S aqui só vira warning no log, nunca interrompe a execução."""
    historico = _carregar_historico()
    historico.append({
        "spec": spec,
        "status": status,
        "quando": datetime.now().isoformat(timespec="seconds"),
    })
    if len(historico) > HISTORICO_MAX:
        historico = historico[-HISTORICO_MAX:]
    try:
        with open(HISTORICO_FILE, "w", encoding="utf-8") as f:
            json.dump(historico, f, indent=2, ensure_ascii=False)
    except Exception:
        logger.warning("Não consegui gravar %s", HISTORICO_FILE, exc_info=True)


class Projeto:
    """Estado do projeto (Cypress OU Playwright) selecionado atualmente.

    Substitui as antigas globais PROJECT_DIR/ENV_FILE/E2E_DIR/CYPRESS_CMD
    reatribuídas em vários pontos do módulo — encapsular num único objeto
    facilita testar e evita que uma reatribuição parcial deixe os valores
    inconsistentes entre si. `cypress_cmd` guarda o binário de execução
    (cypress OU playwright) — nome mantido por compatibilidade com o resto
    do módulo, mas o conteúdo depende de `framework`.
    """

    def __init__(self):
        self.dir = None
        self.framework = None  # "cypress" ou "playwright"
        self.env_file = None
        self.e2e_dir = None
        self.cypress_cmd = None

    def carregar(self, caminho):
        self.dir = caminho
        self.framework = _detectar_framework(caminho) or "cypress"
        if self.framework == "playwright":
            self.env_file = os.path.join(caminho, "env.json")
            self.e2e_dir = os.path.join(caminho, _testdir_playwright(caminho))
            self.cypress_cmd = os.path.join(caminho, "node_modules", ".bin", "playwright.cmd")
        else:
            self.env_file = os.path.join(caminho, "cypress.env.json")
            self.e2e_dir = os.path.join(caminho, "cypress", "e2e")
            self.cypress_cmd = os.path.join(caminho, "node_modules", ".bin", "cypress.cmd")

    def limpar(self):
        self.dir = None
        self.framework = None
        self.env_file = None
        self.e2e_dir = None
        self.cypress_cmd = None


# Projeto de automação (Cypress) atual. dir None = nenhum projeto lembrado/
# válido ainda; a GUI pede pra selecionar um ao abrir (ver RunnerApp.__init__).
projeto = Projeto()
_ultimo_projeto = _carregar_ultimo_projeto()
if _ultimo_projeto:
    projeto.carregar(_ultimo_projeto)
SPEC_TIMEOUT_S = 300  # timeout por spec (evita travar a fila inteira)
JIRA_TIMEOUT_S = 900  # timeout da busca do Jira (o Claude Code lê e escreve
                       # rascunhos de teste — pode levar mais que 1 spec)
NPM_INSTALL_TIMEOUT_S = 300  # timeout do 'npm install' automático em projeto novo
MAX_LOG_LINHAS = 5000  # teto de linhas do log na UI (evita crescer sem limite)

# Itens que compõem um projeto pronto pro /jira-automate rodar de verdade
# (não só o skill): o script que busca no Jira, e a estrutura do framework
# (Cypress OU Playwright) que ele usa como referência de estilo pra escrever
# os rascunhos. Um dicionário por framework — decidido pela pasta de ORIGEM
# da cópia (ver _copiar_projeto_jira), já que é dela que vem tudo isso; a
# pasta de destino pode nem ter framework nenhum ainda (projeto novo/vazio).
ITENS_PROJETO_JIRA_CYPRESS = (
    os.path.join(".claude", "skills", "jira-automate"),
    os.path.join("scripts", "jira-fetch-tasks.js"),
    os.path.join("cypress", "support"),
    os.path.join("cypress", "e2e"),
    "cypress.config.js",
    "package.json",
    # cypress.env.json TAMBÉM é copiado (pedido explícito do Celso: quer
    # projetos novos já nascendo com a mesma sessão/credenciais do projeto
    # de origem, sem preencher tudo de novo) — ver aviso no log em
    # _copiar_projeto_jira, já que isso duplica segredos entre pastas.
    "cypress.env.json",
)
ITENS_PROJETO_JIRA_PLAYWRIGHT = (
    os.path.join(".claude", "skills", "jira-automate"),
    os.path.join("scripts", "jira-fetch-tasks.js"),
    "support",
    "tests",
    "playwright.config.js",
    "package.json",
    # env.json (credenciais/config do projeto Playwright, ex.: Automação
    # CIMED) TAMBÉM é copiado — mesmo motivo do cypress.env.json acima:
    # projeto novo já nasce com a mesma sessão/credenciais da origem.
    "env.json",
)
ITENS_PROJETO_JIRA_POR_FRAMEWORK = {
    "cypress": ITENS_PROJETO_JIRA_CYPRESS,
    "playwright": ITENS_PROJETO_JIRA_PLAYWRIGHT,
}
# Alias mantido pro nome antigo (cypress é o framework "padrão" quando não
# dá pra detectar nenhum dos dois numa pasta vazia).
ITENS_PROJETO_JIRA = ITENS_PROJETO_JIRA_CYPRESS
# Itens OPCIONAIS na cópia (ver _copiar_projeto_jira) — não entram na checagem
# de "projeto pronto" (ITENS_PROJETO_JIRA_POR_FRAMEWORK/_pasta_projeto_pronta)
# porque nem todo projeto existente tem isso (ex.: AutomaçãoSebrae_Homolog/
# Youtube não têm "cypress/environments" — se fosse obrigatório, esses
# projetos reais passariam a ser considerados "incompletos" à toa). Só a
# pasta-modelo Cypress mais nova (ver conversa) usa esse padrão de config por
# ambiente (dev/qa/staging/prod), copiada quando existir, ignorada quando não
# existir. Não tem equivalente Playwright ainda.
ITENS_OPCIONAIS_COPIA_JIRA = (
    os.path.join("cypress", "environments"),
)
# Nunca copiar: dependências e artefatos gerados — pesados e/ou específicos
# da máquina/execução de origem (node_modules é reinstalado via `npm install`
# depois, ver _worker_jira) — e os próprios specs (*.cy.js/*.spec.js/*.spec.ts)
# da pasta de testes, pra não levar os testes do projeto de origem pro
# projeto novo (pedido explícito do Celso: só a estrutura/suporte, não os
# specs em si). Um conjunto de padrões por framework, pelo mesmo motivo do
# ITENS_PROJETO_JIRA_POR_FRAMEWORK acima.
IGNORAR_COPIA_CYPRESS = shutil.ignore_patterns(
    "node_modules", ".git", "screenshots", "videos", "downloads", "*.log", "*.cy.js")
IGNORAR_COPIA_PLAYWRIGHT = shutil.ignore_patterns(
    "node_modules", ".git", "screenshots", "test-results", "playwright-report",
    "videos", "downloads", "*.log", "*.spec.js", "*.spec.ts")
IGNORAR_COPIA_POR_FRAMEWORK = {
    "cypress": IGNORAR_COPIA_CYPRESS,
    "playwright": IGNORAR_COPIA_PLAYWRIGHT,
}

# Campos do formulário "Configurar projeto" (ver _janela_config_projeto), um
# conjunto por framework — cada item é (chave, rótulo, mascarar, tipo).
# tipo "config_js_baseurl" é especial: não é uma chave do JSON de env, e sim
# o baseUrl dentro do cypress.config.js (lido/gravado via
# _ler_base_url_config_js/_gravar_base_url_config_js); tipo "env" é uma
# chave literal do arquivo de env (cypress.env.json ou env.json). Os campos
# de Jira (JIRA_EMAIL/JIRA_API_TOKEN/JIRA_PROJECT_KEY) aparecem nos dois
# frameworks — antes só davam pra editar direto no .json.
CAMPOS_CONFIG_POR_FRAMEWORK = {
    "cypress": (
        ("__base_url__", "Base URL (cypress.config.js)", False, "config_js_baseurl"),
        ("cpf", "CPF (cypress.env.json)", False, "env"),
        ("senha", "Senha (cypress.env.json)", True, "env"),
        ("JIRA_EMAIL", "E-mail do Jira", False, "env"),
        ("JIRA_API_TOKEN", "Token da API do Jira", True, "env"),
        ("JIRA_PROJECT_KEY", "Chave do projeto no Jira (ex.: SFQA)", False, "env"),
    ),
    "playwright": (
        ("sfBaseUrl", "Base URL (env.json)", False, "env"),
        ("sfUsername", "Usuário Salesforce (env.json)", False, "env"),
        ("sfPassword", "Senha Salesforce (env.json)", True, "env"),
        ("sfSecurityToken", "Security Token Salesforce (env.json)", True, "env"),
        ("sfTotpSecret", "TOTP Secret / 2FA (env.json)", True, "env"),
        ("JIRA_EMAIL", "E-mail do Jira", False, "env"),
        ("JIRA_API_TOKEN", "Token da API do Jira", True, "env"),
        ("JIRA_PROJECT_KEY", "Chave do projeto no Jira (ex.: SFQA)", False, "env"),
    ),
}

# Paleta CLARA — mantida funcional (toggle Claro/Escuro continua existindo),
# mas SEM o mesmo tratamento "glass"/gradiente do escuro (o pedido do Celso
# é um produto dark-first). Só realinha os acentos com a marca nova
# (azul/roxo/vermelho) pra não destoar do tema escuro.
PALETA_CLARA = {
    "bg": "#f7f7f5",          # fundo geral (cinza bem clarinho, quente)
    "surface": "#ffffff",     # cards (tabela, log, evidência) — branco puro
    "header": "#efefec",      # faixa do cabeçalho (mesma família do fundo)
    "header_txt": "#212529",  # texto escuro sobre o cabeçalho claro
    "azul": "#3B82F6",        # acento de marca (azul)
    "azul_hover": "#2563eb",
    "cinza": "#6c757d",
    "cinza_hover": "#5a6268",
    "roxo": "#7C3AED",        # acento de marca (roxo)
    "roxo_hover": "#6d28d9",
    "verde": "#16a34a",       # sucesso (mais escuro que o do tema dark p/ contraste em fundo claro)
    "amarelo": "#d97706",     # execução/aviso
    "acento": "#3B82F6",      # destaque — mesmo azul de marca (era ciano)
    "acento2": "#7C3AED",     # destaque — mesmo roxo de marca (era violeta elétrico)
    "texto": "#212529",       # texto escuro (corpo, sobre o cinza claro — legibilidade)
    "muted": "#6b7280",       # texto secundário
    "sel": "#e5e7eb",         # seleção na tabela
    "linha_alt": "#f8f9fa",
    "log_bg": "#000000",      # LOG PRETO (igual nos dois temas)
    "log_fg": "#e0e0e0",
    "btn_dis": "#f3f4f6",
    "stop": "#EF4444",        # identidade do Parar (outline vermelho, mesmo vermelho de marca)
    "stop_hover": "#dc2626",
    "stop_bg_hover": "#fef2f2",  # tingimento do hover do Parar
    "borda": "#e5e7eb",       # hairline (1px, cinza claro)
}

# Paleta ESCURA — visual "Automação de Testes" (dark premium, inspirado em
# VS Code/GitHub Desktop/Azure DevOps/Postman/Fluent Design 2). Três camadas
# de profundidade: bg (janela) < header/painel < surface (cards) — cada uma
# um pouco mais clara que a anterior, dando a sensação de camadas empilhadas
# (aproximação de "glass" sem blur real, que o Tkinter não suporta).
PALETA_ESCURA = {
    "bg": "#0B1220",          # fundo da janela
    "surface": "#1B263B",     # cards (tabela, log, evidência, dashboard)
    "header": "#131D2E",      # topbar/painéis (camada intermediária)
    "header_txt": "#FFFFFF",
    "azul": "#3B82F6",        # acento de marca (Play Tudo, evidências, foco da busca)
    "azul_hover": "#2f6fe0",
    "cinza": "#8a8a83",       # Parar (outline neutro quando não está rodando)
    "cinza_hover": "#a0a098",
    "roxo": "#7C3AED",        # acento de marca (Play Selecionados)
    "roxo_hover": "#9333EA",
    "verde": "#22C55E",       # sucesso (Passed, dashboard)
    "amarelo": "#F59E0B",     # execução/aviso (Running)
    "acento": "#3B82F6",
    "acento2": "#7C3AED",
    "texto": "#FFFFFF",
    "muted": "#94A3B8",       # texto secundário
    "sel": "#243247",         # seleção na tabela (mesma cor da borda, um tom acima do card)
    "linha_alt": "#161F30",   # linha alternada (entre header e surface)
    "log_bg": "#05070C",      # console quase preto, estilo terminal do VSCode
    "log_fg": "#d4d4d4",      # cinza claro clássico de terminal (não branco puro)
    "btn_dis": "#1A2332",
    "stop": "#EF4444",        # identidade do Parar (vermelho de marca)
    "stop_hover": "#f65f5f",
    "stop_bg_hover": "#3f1d1d",  # tingimento do hover do Parar
    "borda": "#243247",       # hairline (1px)
}

# status -> (cor do texto, cor de fundo da célula) — "soft badge": no tema
# claro, fundo clarinho + texto escuro da MESMA cor (sem neon em fundo
# branco); no escuro, o mesmo espírito invertido (fundo escurinho + texto
# vivo). "Running" fica só com o texto em destaque (fundo normal da
# tabela), por não ser um resultado final. Nomes em inglês (Waiting/Running/
# Passed/Failed/Skipped/Error) por pedido do Celso — "—" continua à parte,
# é o estado "nunca rodou ainda", não uma badge de resultado.
STATUS_CORES_CLARO = {
    "—": ("#6b7280", PALETA_CLARA["surface"]),
    "Waiting": ("#475569", "#e2e8f0"),
    "Running": ("#b45309", PALETA_CLARA["surface"]),
    "Passed": ("#166534", "#dcfce7"),
    "Failed": ("#991b1b", "#fee2e2"),
    "Skipped": ("#1d4ed8", "#dbeafe"),
    "Error": ("#991b1b", "#fee2e2"),
}
STATUS_CORES_ESCURO = {
    "—": ("#94A3B8", PALETA_ESCURA["surface"]),
    "Waiting": ("#94A3B8", "#243247"),
    "Running": ("#FBBF24", PALETA_ESCURA["surface"]),
    "Passed": ("#4ADE80", "#123321"),
    "Failed": ("#F87171", "#3F1414"),
    "Skipped": ("#60A5FA", "#132339"),
    "Error": ("#F87171", "#3F1414"),
}

TEMA_ESCURO = _carregar_tema_escuro()   # lembrado do CONFIG_FILE
PALETA = PALETA_ESCURA if TEMA_ESCURO else PALETA_CLARA   # dict "ativo"
STATUS_CORES = STATUS_CORES_ESCURO if TEMA_ESCURO else STATUS_CORES_CLARO

# Fontes (definidas em runtime)
FONTE = "Segoe UI"            # fonte geral
FONTE_BTN = ("Segoe UI", "bold")  # (família, peso) dos botões
FONTE_NEGRITO = ("Segoe UI", "bold")  # (família, peso) de títulos/cabeçalhos
FONTE_ICONE = None            # fonte de ícones (None = sem ícone, só texto)
FONTE_CONSOLE = "Consolas"    # fonte do console/log (resolvida em runtime, ver fonte_console)

# Glifos da fonte de ícones (Segoe Fluent Icons / Segoe MDL2 Assets — mesmos
# codepoints nas duas). Confirmados visualmente antes de usar (ver conversa).
ICONE_PLAY = ""
ICONE_STOP = ""
ICONE_REFRESH = ""
ICONE_VASSOURA = ""  # broom — confirmado visualmente (ver conversa)


ICONE_FOLDER = ""
ICONE_SOL = ""
ICONE_LUA = ""


ICONE_BUSCA = ""
ICONE_CONSTRUCAO = ""  # "Repair" (1 chave de fenda/ferramenta) - confirmado visualmente


def escolher_fonte(root):
    """Escolhe a melhor fonte geral: Inter > Roboto > Segoe UI."""
    try:
        disponiveis = set(tkfont.families(root))
    except Exception:
        return "Segoe UI"
    for f in ("Inter", "Roboto", "Segoe UI"):
        if f in disponiveis:
            return f
    return "Segoe UI"


def fonte_botao(root):
    """Fonte dos botões — prefere Inter Medium (peso no nome da família).
    Retorna (família, peso). Famílias '* Medium/Semibold' usam peso 'normal'
    (o peso já está no nome); as demais usam 'bold' para dar destaque."""
    try:
        disponiveis = set(tkfont.families(root))
    except Exception:
        return ("Segoe UI", "bold")
    for fam in ("Inter Medium", "Roboto Medium", "Segoe UI Semibold"):
        if fam in disponiveis:
            return (fam, "normal")
    for fam in ("Inter", "Roboto", "Segoe UI"):
        if fam in disponiveis:
            return (fam, "bold")
    return ("Segoe UI", "bold")


def fonte_negrito(root):
    """Fonte dos títulos/cabeçalhos — prefere um peso Semibold real da família
    instalada (traços mais limpos que o negrito sintético do Tk)."""
    try:
        disponiveis = set(tkfont.families(root))
    except Exception:
        return ("Segoe UI", "bold")
    for fam in ("Inter SemiBold", "Roboto Medium", "Segoe UI Semibold"):
        if fam in disponiveis:
            return (fam, "normal")
    for fam in ("Inter", "Roboto", "Segoe UI"):
        if fam in disponiveis:
            return (fam, "bold")
    return ("Segoe UI", "bold")


def fonte_icone(root):
    """Fonte de ícones — Segoe Fluent Icons (Windows 11) ou Segoe MDL2 Assets
    (Windows 10) como alternativa; ambas trazem os mesmos glifos (play, stop,
    refresh, save) nos codepoints usados aqui. Se nenhuma estiver instalada,
    retorna None e os botões caem para texto puro (sem quebrar nada)."""
    try:
        disponiveis = set(tkfont.families(root))
    except Exception:
        return None
    for fam in ("Segoe Fluent Icons", "Segoe MDL2 Assets"):
        if fam in disponiveis:
            return fam
    return None


def fonte_console(root):
    """Fonte do console/log — prefere Cascadia Code (a mesma fonte padrão do
    VS Code, ver pedido de 'inspirar no terminal do VSCode') > Consolas.
    JetBrains Mono foi cogitada mas NÃO está instalada nesta máquina
    (verificado via tkfont.families antes de usar — ver conversa)."""
    try:
        disponiveis = set(tkfont.families(root))
    except Exception:
        return "Consolas"
    for fam in ("Cascadia Code", "Consolas"):
        if fam in disponiveis:
            return fam
    return "Consolas"

# status -> rótulo exibido (com emoji)
STATUS_ICONE = {
    "—": "—",
    "Waiting": "🕒 Waiting",
    "Running": "⏳ Running",
    "Passed": "✅ Passed",
    "Failed": "❌ Failed",
    "Skipped": "⏭️ Skipped",
    "Error": "⚠️ Error",
}

# Ícone por tipo de teste, decidido por palavra-chave no nome do arquivo
# (case-insensitive) — pedido do Celso no redesign; 🧪 é o default pros specs
# que não batem com nenhuma palavra-chave.
ICONES_SPEC = (
    ("login", "🔐"),
    ("carrinho", "🛒"),
    ("checkout", "💳"),
    ("logout", "🚪"),
    ("smoke", "🧪"),
)


def _icone_para_spec(nome_arquivo):
    nome_min = nome_arquivo.lower()
    for palavra, icone in ICONES_SPEC:
        if palavra in nome_min:
            return icone
    return "🧪"


# Tradução automática dos erros mais comuns do Cypress/Mocha para o log.
_TRAD_CLASSE_ERRO = {
    "AssertionError": "Erro de asserção",
    "CypressError": "Erro do Cypress",
    "TimeoutError": "Erro de tempo esgotado",
    "TypeError": "Erro de tipo",
    "ReferenceError": "Erro de referência",
    "Error": "Erro",
}

# (padrão em inglês, tradução) — aplicados em ordem sobre o texto após a classe
# do erro. Mantém seletores/valores técnicos (entre `crases` ou aspas) intactos.
_TRAD_FRASES = [
    (r"Timed out retrying after (\d+)ms:\s*", r"Tempo esgotado após tentar por \1ms: "),
    (r"Expected to find element:\s*(`[^`]+`),?\s*but never found it\.?",
     r"Esperava encontrar o elemento \1, mas ele nunca apareceu."),
    (r"Expected to find content:\s*(.+?)\s+within the element:\s*(.+?),?\s*but never did\.?",
     r"Esperava encontrar o conteúdo \1 dentro do elemento \2, mas nunca encontrou."),
    (r"expected (.+?) to equal (.+)$", r"esperava que \1 fosse igual a \2"),
    (r"expected (.+?) to include (.+)$", r"esperava que \1 contivesse \2"),
    (r"expected (.+?) to be (.+)$", r"esperava que \1 fosse \2"),
    (r"failed because this element is detached from the DOM\.?",
     "falhou porque esse elemento foi removido do DOM (a página mudou/recarregou antes da ação)."),
    (r"is not visible", "não está visível"),
    (r"is disabled", "está desabilitado"),
    (r"but never found it", "mas ele nunca apareceu"),
]


def traduzir_erro(motivo):
    """Traduz/explica em PT-BR os erros mais comuns do Cypress. Mantém a classe
    do erro e os trechos técnicos (seletores, valores) como estão — só traduz
    a frase-base ao redor deles. Se não reconhecer o padrão, devolve como veio."""
    if ":" not in motivo:
        return motivo
    classe, resto = motivo.split(":", 1)
    classe = classe.strip()
    resto = resto.strip()
    classe_pt = _TRAD_CLASSE_ERRO.get(classe, classe)
    for padrao, troca in _TRAD_FRASES:
        resto = re.sub(padrao, troca, resto)
    return f"{classe_pt}: {resto}"


# "IA sugerindo próximos passos" do redesign — na prática, regras locais
# (sem chamada a LLM nenhuma) que casam com o texto já traduzido por
# traduzir_erro() e devolvem uma sugestão objetiva do que checar. NÃO edita
# o teste automaticamente (correção automática de verdade mexeria no código
# do usuário sem revisão — optamos por só sugerir, nunca aplicar sozinho).
_SUGESTOES_ERRO = [
    ("tempo esgotado", "Considere aumentar o defaultCommandTimeout no "
                        "cypress.config.js, ou verificar se a aplicação/API "
                        "está lenta ou fora do ar."),
    ("nunca apareceu", "O seletor pode ter mudado — confira se o elemento "
                        "ainda existe na tela com esse mesmo seletor."),
    ("removido do dom", "A página provavelmente recarregou/mudou antes da "
                         "ação — considere esperar um estado estável antes "
                         "de interagir."),
    ("está desabilitado", "O elemento está desabilitado no momento da ação — "
                           "confira se falta uma etapa anterior no teste "
                           "(ex.: preencher outro campo antes)."),
    ("não está visível", "O elemento existe mas não está visível — pode "
                          "estar atrás de outro componente ou fora da área "
                          "visível da tela."),
    ("credenciais", "Confira se o usuário/senha de teste ainda são válidos "
                     "no ambiente."),
]


def sugerir_proximo_passo(motivo_traduzido):
    """Casa o motivo (já em PT-BR) contra padrões conhecidos e devolve uma
    sugestão objetiva, ou None se nada bateu."""
    motivo_low = motivo_traduzido.lower()
    for chave, sugestao in _SUGESTOES_ERRO:
        if chave in motivo_low:
            return sugestao
    return None


def _confiar_pasta_claude(pasta):
    """Marca `pasta` como confiável no config global do Claude Code
    (~/.claude.json) ANTES de rodar `claude -p` nela — senão o Claude Code
    ignora silenciosamente as permissões de .claude/settings.json em
    qualquer pasta cujo caminho nunca tenha passado pelo trust dialog
    interativo (o caso de TODA pasta nova criada pelo scaffold-copy do
    Automation, que tem um caminho que nunca existiu antes). Só cria/
    atualiza a entrada dessa pasta — não mexe em mais nada do arquivo.
    Retorna True se conseguiu confirmar/gravar, False se algo falhou (quem
    chama decide se segue mesmo assim)."""
    caminho_config = os.path.join(os.path.expanduser("~"), ".claude.json")
    try:
        with open(caminho_config, "r", encoding="utf-8") as f:
            dados = json.load(f)
    except Exception:
        logger.warning("Não consegui ler %s pra marcar a pasta como confiável",
                        caminho_config, exc_info=True)
        return False
    projetos = dados.setdefault("projects", {})
    chave_nova = os.path.normpath(pasta).replace("\\", "/")
    # Já existe uma entrada pra essa pasta (com outra variação de barra ou
    # maiúscula/minúscula)? Só atualiza a flag nela, sem duplicar.
    alvo = chave_nova.lower()
    chave = next((c for c in projetos if c.replace("\\", "/").lower() == alvo), chave_nova)
    entrada = projetos.setdefault(chave, {
        "allowedTools": [], "mcpContextUris": [], "enabledMcpjsonServers": [],
        "disabledMcpjsonServers": [], "projectOnboardingSeenCount": 0,
        "hasClaudeMdExternalIncludesApproved": False,
        "hasClaudeMdExternalIncludesWarningShown": False,
    })
    if entrada.get("hasTrustDialogAccepted") is True:
        return True  # já estava confiável, nada a gravar
    entrada["hasTrustDialogAccepted"] = True
    try:
        with open(caminho_config, "w", encoding="utf-8") as f:
            json.dump(dados, f, indent=2, ensure_ascii=False)
    except Exception:
        logger.warning("Não consegui gravar %s", caminho_config, exc_info=True)
        return False
    return True


def _matar_processo(p):
    """Encerra o processo do Cypress e sua árvore de filhos (Electron/browser).

    p.terminate() sozinho só mata o processo do Node — no Windows o Electron/
    browser filho costuma sobreviver e ficar órfão. taskkill /T mata a árvore
    inteira pelo PID."""
    if p is None or p.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(p.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        else:
            p.terminate()
    except Exception:
        logger.exception("Falha ao encerrar processo do Cypress (pid=%s)", getattr(p, "pid", None))


def _pids_arvore(pid_raiz):
    """Retorna [pid_raiz] + todos os PIDs descendentes (via wmic — mesma
    fonte que o `taskkill /T` usa por trás pra achar a árvore inteira).
    Só faz sentido no Windows; usado pra suspender/retomar TODOS os
    processos da busca do Jira (o `claude -p` pode ter filhos: node, etc.),
    não só o processo raiz — senão a pausa fica incompleta."""
    pids = [pid_raiz]
    try:
        saida = subprocess.run(
            ["wmic", "process", "where", f"(ParentProcessId={pid_raiz})", "get", "ProcessId"],
            capture_output=True, text=True, timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW)
        for linha in saida.stdout.splitlines():
            linha = linha.strip()
            if linha.isdigit():
                pids.extend(_pids_arvore(int(linha)))
    except Exception:
        logger.warning("Não consegui listar processos filhos de pid=%s", pid_raiz, exc_info=True)
    return pids


def _suspender_ou_retomar_arvore(pid_raiz, suspender):
    """Suspende (congela) ou retoma toda a árvore de processos a partir de
    `pid_raiz`, via NtSuspendProcess/NtResumeProcess (ntdll) — mesma técnica
    usada por ferramentas como o Process Explorer pra "Suspend"; não exige
    nenhuma dependência extra (psutil não está instalado nesta máquina, ver
    conversa). Só funciona no Windows e só enquanto o app continuar aberto —
    não sobrevive a fechar o processo."""
    if os.name != "nt":
        return
    kernel32 = ctypes.windll.kernel32
    ntdll = ctypes.windll.ntdll
    PROCESS_SUSPEND_RESUME = 0x0800
    for pid in _pids_arvore(pid_raiz):
        handle = kernel32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
        if not handle:
            continue
        try:
            if suspender:
                ntdll.NtSuspendProcess(handle)
            else:
                ntdll.NtResumeProcess(handle)
        except Exception:
            logger.warning("Falha ao %s pid=%s", "suspender" if suspender else "retomar",
                            pid, exc_info=True)
        finally:
            kernel32.CloseHandle(handle)


# Extensões de spec por framework — Cypress usa *.cy.js; Playwright usa
# *.spec.js/*.spec.ts (convenção do projeto Automação CIMED e padrão do
# `@playwright/test`).
EXTENSOES_SPEC = {
    "cypress": (".cy.js",),
    "playwright": (".spec.js", ".spec.ts"),
}


def listar_specs():
    """Retorna caminhos relativos (com / ) de todos os specs do framework
    ativo (ver projeto.framework), dentro de projeto.e2e_dir."""
    specs = []
    if not projeto.e2e_dir or not os.path.isdir(projeto.e2e_dir):
        return specs
    extensoes = EXTENSOES_SPEC.get(projeto.framework, (".cy.js",))
    for raiz, _dirs, arquivos in os.walk(projeto.e2e_dir):
        for a in sorted(arquivos):
            if a.endswith(extensoes):
                full = os.path.join(raiz, a)
                rel = os.path.relpath(full, projeto.dir).replace("\\", "/")
                specs.append(rel)
    return sorted(specs)


def _pasta_drafts_texto(pasta_projeto):
    """Caminho (relativo, só pra exibir em texto/log) da pasta _drafts/ do
    /jira-automate — cypress/e2e/_drafts/ ou <testDir>/_drafts/, conforme o
    framework detectado em `pasta_projeto`."""
    if _detectar_framework(pasta_projeto) == "playwright":
        return f"{_testdir_playwright(pasta_projeto)}/_drafts/"
    return "cypress/e2e/_drafts/"


def _pasta_do_spec(spec):
    """Agrupa `spec` (caminho relativo ao projeto) pela subpasta dentro de
    e2e_dir — ex.: 'cypress/e2e/carrinho/x.cy.js' -> 'carrinho',
    'tests/x.spec.js' -> '(raiz)'. Genérico o bastante pra funcionar tanto
    com a estrutura fixa do Cypress (cypress/e2e/...) quanto com o testDir
    (qualquer profundidade) do Playwright."""
    partes = spec.split("/")
    rel_e2e = os.path.relpath(projeto.e2e_dir, projeto.dir).replace("\\", "/")
    prefixo = rel_e2e.split("/") if rel_e2e != "." else []
    meio = partes[len(prefixo):-1]
    return meio[0] if meio else "(raiz)"


class RoundedButton(tk.Canvas):
    """Botão arredondado (pílula) desenhado em Canvas.

    Estilo OUTLINE por padrão (fundo transparente = mesma cor do canvas ao
    redor, borda e texto neutros) — é o visual "secundário". Só quem precisa
    de destaque sólido (o Play) passa bg/fg/border explícitos. Aceita um
    glifo de ícone opcional (fonte Segoe Fluent Icons/MDL2) antes do texto."""

    def __init__(self, parent, text="", command=None,
                 bg=None, bg_hover=None, fg=None,
                 bg_canvas=None, radius=None, padx=18, pady=10,
                 border=None, font=None, state="normal", icon=None):
        # bg_canvas=None (em vez de default PALETA["bg"] fixo) — resolvido
        # aqui dentro, em runtime, pra acompanhar o tema atual mesmo depois
        # de uma troca claro/escuro (default de argumento só roda 1x, na
        # definição da classe, e ficaria preso na cor do tema de então).
        bg_canvas = bg_canvas if bg_canvas is not None else PALETA["bg"]
        if font is None:
            # Fonte dos botões: Inter Medium (peso no nome da família) quando
            # instalada; senão cai no melhor disponível resolvido em runtime.
            font = (FONTE_BTN[0], 10, FONTE_BTN[1])
        peso = font[2] if len(font) > 2 else "normal"
        self._font = tkfont.Font(family=font[0], size=font[1], weight=peso)
        self._icon = icon
        self._icon_font = tkfont.Font(family=FONTE_ICONE, size=font[1] + 3) if (icon and FONTE_ICONE) else None
        self._text = text
        self._command = command
        # Outline por padrão: fundo = cor do canvas ao redor (parece
        # "transparente"), texto/borda cinza-neutro. Só sobrescreve quem
        # passar valores explícitos (ex.: os botões Play, em azul sólido).
        self._bg = bg if bg is not None else bg_canvas
        self._bg_hover = bg_hover if bg_hover is not None else PALETA["sel"]
        self._fg = fg if fg is not None else PALETA["texto"]
        self._border = border if border is not None else PALETA["borda"]
        self._state = state
        self._anim_job = None  # after() agendado da transição de hover (ver _animar)
        self._padx = padx
        self._icon_w = self._icon_font.measure(icon) if self._icon_font else 0
        self._gap = 6 if self._icon_w else 0
        self._cw = self._icon_w + self._gap + self._font.measure(text) + 2 * padx
        self._ch = self._font.metrics("linespace") + 2 * pady
        self._r = radius if radius is not None else self._ch // 2
        super().__init__(parent, width=self._cw, height=self._ch,
                         highlightthickness=0, bd=0, bg=bg_canvas)
        self._desenhar()
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonRelease-1>", self._release)

    def _rrect(self, x1, y1, x2, y2, r):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.create_polygon(pts, smooth=True, splinesteps=36)

    def _fill(self, hover=False):
        if self._state == "disabled":
            return PALETA["btn_dis"]
        return self._bg_hover if hover else self._bg

    def _desenhar(self, hover=False):
        self.delete("all")
        self._shape = self._rrect(1, 1, self._cw - 1, self._ch - 1, self._r)
        borda = self._border if self._state != "disabled" else PALETA["borda"]
        self.itemconfig(self._shape, fill=self._fill(hover), outline=borda, width=1)
        cor_txt = self._fg if self._state != "disabled" else PALETA["muted"]
        if self._icon_font and self._icon:
            largura_total = self._icon_w + self._gap + self._font.measure(self._text)
            x0 = (self._cw - largura_total) // 2
            self.create_text(x0 + self._icon_w // 2, self._ch // 2, text=self._icon,
                             fill=cor_txt, font=self._icon_font)
            self.create_text(x0 + self._icon_w + self._gap + self._font.measure(self._text) // 2,
                             self._ch // 2, text=self._text, fill=cor_txt, font=self._font)
        else:
            self.create_text(self._cw // 2, self._ch // 2, text=self._text, fill=cor_txt, font=self._font)
        self.configure(cursor="hand2" if self._state == "normal" else "arrow")

    def _animar(self, cor_ini, cor_fim, passo=0, passos=5):
        """Transição de cor em ~120ms (5 passos de 24ms) em vez do troca-e-
        pronto instantâneo — a única micro-animação "de verdade" pedida no
        redesign (as demais, como fade de opacidade, o Tkinter não suporta
        por widget)."""
        if self._anim_job:
            self.after_cancel(self._anim_job)
            self._anim_job = None
        if self._state != "normal":
            return
        self.itemconfig(self._shape, fill=_lerp_cor(cor_ini, cor_fim, passo / passos))
        if passo < passos:
            self._anim_job = self.after(24, lambda: self._animar(cor_ini, cor_fim, passo + 1, passos))

    def _enter(self, _):
        if self._state == "normal":
            self._animar(self._bg, self._bg_hover)

    def _leave(self, _):
        if self._state == "normal":
            self._animar(self._bg_hover, self._bg)

    def _release(self, e):
        if self._state == "normal" and 0 <= e.x <= self._cw and 0 <= e.y <= self._ch and self._command:
            self._command()

    def set_state(self, s):
        self._state = s
        self._desenhar()

    def set_text(self, texto):
        """Troca o texto e reajusta a largura do botão (ex.: "Parar" <->
        "Retomar", que têm larguras diferentes) — usado pelo toggle de
        pausa do Automation."""
        self._text = texto
        self._cw = self._icon_w + self._gap + self._font.measure(texto) + 2 * self._padx
        self.configure(width=self._cw)
        self._desenhar()


class ToggleSwitch(tk.Canvas):
    """Interruptor On/Off em formato pílula (verde sólido = ligado, vermelho
    sólido = desligado, bolinha branca desliza pro lado correspondente) —
    usado para ligar/desligar a feature Automation por completo, não só
    disparar uma busca (ver _alternar_automation)."""

    COR_ON = "#43a047"
    COR_OFF = "#e53935"

    def __init__(self, parent, value=True, command=None, bg_canvas=None,
                 width=58, height=30, cor_on=None, cor_off=None,
                 cor_texto_on="#ffffff", cor_texto_off="#ffffff", cor_borda=None,
                 texto_on="ON", texto_off="OFF"):
        bg_canvas = bg_canvas if bg_canvas is not None else PALETA["bg"]
        super().__init__(parent, width=width, height=height,
                         highlightthickness=0, bd=0, bg=bg_canvas)
        self._value = bool(value)
        self._command = command
        # Cores/textos por instância (default = verde/vermelho + ON/OFF) —
        # permite variantes tipo o toggle preto/branco Claro/Escuro do tema,
        # sem duplicar a classe.
        self._cor_on = cor_on if cor_on is not None else self.COR_ON
        self._cor_off = cor_off if cor_off is not None else self.COR_OFF
        self._cor_texto_on = cor_texto_on
        self._cor_texto_off = cor_texto_off
        self._cor_borda = cor_borda
        self._texto_on = texto_on
        self._texto_off = texto_off
        # NUNCA usar self._w/self._h aqui — tk.Widget já usa self._w
        # internamente pra guardar o path Tcl do próprio widget; sobrescrever
        # com um int quebra silenciosamente TODO método Tk depois (delete,
        # create_*...) com "invalid command name" (bug real, achado ao testar
        # o redesign — só não tinha aparecido antes porque eu nunca tinha de
        # fato verificado o toggle rodando, ver conversa).
        self._largura = width
        self._altura = height
        self._desenhar()
        self.bind("<ButtonRelease-1>", self._toggle)
        self.configure(cursor="hand2")

    def _rrect(self, x1, y1, x2, y2, r):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.create_polygon(pts, smooth=True, splinesteps=36)

    def _desenhar(self):
        self.delete("all")
        cor = self._cor_on if self._value else self._cor_off
        borda = self._cor_borda if self._cor_borda is not None else cor
        r = self._altura // 2  # raio = metade da altura -> pílula 100% arredondada nas pontas
        trilho = self._rrect(1, 1, self._largura - 1, self._altura - 1, r)
        self.itemconfig(trilho, fill=cor, outline=borda)
        raio_bola = r - 3
        cx = (self._largura - r) if self._value else r
        # Texto do lado oposto à bolinha (que fica do lado ativo) — ancorado
        # na ponta (não centralizado num x fixo) pra caber texto de
        # qualquer tamanho ("ON"/"OFF" ou "Escuro"/"Claro").
        texto = self._texto_on if self._value else self._texto_off
        cor_texto = self._cor_texto_on if self._value else self._cor_texto_off
        if self._value:
            self.create_text(8, self._altura // 2, text=texto, fill=cor_texto,
                             anchor="w", font=(FONTE_NEGRITO[0], 8, FONTE_NEGRITO[1]))
        else:
            self.create_text(self._largura - 8, self._altura // 2, text=texto, fill=cor_texto,
                             anchor="e", font=(FONTE_NEGRITO[0], 8, FONTE_NEGRITO[1]))
        self.create_oval(cx - raio_bola, self._altura // 2 - raio_bola,
                         cx + raio_bola, self._altura // 2 + raio_bola,
                         fill="#ffffff", outline="#d1d5db")

    def _toggle(self, _e=None):
        self.set(not self._value, chamar_command=True)

    def get(self):
        return self._value

    def set(self, value, chamar_command=False):
        self._value = bool(value)
        self._desenhar()
        if chamar_command and self._command:
            self._command(self._value)


class Card(tk.Frame):
    """Container com cantos arredondados (fundo desenhado em Canvas) — dá o
    efeito de "card" branco flutuando sobre o cinza clarinho da janela.

    O conteúdo real (Treeview, Text etc.) vai dentro de `.corpo`, que é
    posicionado por cima do Canvas com um pequeno respiro nas bordas."""

    def __init__(self, parent, bg_janela, bg_card=None, borda=None, radius=12, respiro=1):
        bg_card = bg_card if bg_card is not None else PALETA["surface"]
        borda = borda if borda is not None else PALETA["borda"]
        super().__init__(parent, bg=bg_janela)
        self._radius = radius
        self._bg_card = bg_card
        self._borda = borda
        self._canvas = tk.Canvas(self, bg=bg_janela, highlightthickness=0, bd=0)
        self._canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self.corpo = tk.Frame(self, bg=bg_card)
        self.corpo.place(x=respiro, y=respiro, relwidth=1, relheight=1,
                          width=-2 * respiro, height=-2 * respiro)
        self._canvas.bind("<Configure>", self._redesenhar)

    def _redesenhar(self, _event=None):
        self._canvas.delete("all")
        w = max(self._canvas.winfo_width(), 2 * self._radius + 1)
        h = max(self._canvas.winfo_height(), 2 * self._radius + 1)
        r = self._radius
        sombra = _sprite_sombra(w, h, r)
        if sombra is not None:
            self._sombra_img = ImageTk.PhotoImage(sombra)  # guarda ref — Tk não segura sozinho
            self._canvas.create_image(-6, -4, anchor="nw", image=self._sombra_img)
        pts = [r, 0, w - r, 0, w, 0, w, r, w, h - r, w, h,
               w - r, h, r, h, 0, h, 0, h - r, 0, r, 0, 0]
        self._canvas.create_polygon(pts, smooth=True, splinesteps=36,
                                    fill=self._bg_card, outline=self._borda, width=1)


class GroupBox(tk.Frame):
    """Como o Card, mas se ajusta ao TAMANHO DO PRÓPRIO CONTEÚDO em vez de
    exigir um tamanho dado de fora (o Card usa `place`, que precisa que o pai
    já dite o tamanho — não serve pra agrupar botões numa toolbar, que deve
    encolher/crescer com a quantidade de botões). Usado pra agrupar botões
    por função com uma borda arredondada, igual a dos próprios botões."""

    def __init__(self, parent, bg_janela, bg_card=None, borda=None, radius=14, respiro=6):
        bg_card = bg_card if bg_card is not None else PALETA["surface"]
        borda = borda if borda is not None else PALETA["borda"]
        super().__init__(parent, bg=bg_janela)
        self._radius = radius
        self._bg_card = bg_card
        self._borda = borda
        self._canvas = tk.Canvas(self, bg=bg_janela, highlightthickness=0, bd=0)
        self._canvas.place(x=0, y=0, relwidth=1, relheight=1)
        tk.Misc.lower(self._canvas)  # Canvas.lower() é tag_lower (itens), não serve pra z-order do widget
        self.corpo = tk.Frame(self, bg=bg_card)
        self.corpo.pack(padx=respiro, pady=respiro)
        self._canvas.bind("<Configure>", self._redesenhar)

    def _redesenhar(self, _event=None):
        self._canvas.delete("all")
        w = max(self._canvas.winfo_width(), 2 * self._radius + 1)
        h = max(self._canvas.winfo_height(), 2 * self._radius + 1)
        r = self._radius
        sombra = _sprite_sombra(w, h, r)
        if sombra is not None:
            self._sombra_img = ImageTk.PhotoImage(sombra)  # guarda ref — Tk não segura sozinho
            self._canvas.create_image(-6, -4, anchor="nw", image=self._sombra_img)
        pts = [r, 0, w - r, 0, w, 0, w, r, w, h - r, w, h,
               w - r, h, r, h, 0, h, 0, h - r, 0, r, 0, 0]
        self._canvas.create_polygon(pts, smooth=True, splinesteps=36,
                                    fill=self._bg_card, outline=self._borda, width=1)


class RunnerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Automação de Testes — Analista de Testes Automatizados")
        # fator de escala do monitor (1.0 a 96 dpi; ~1.5 a 150%)
        try:
            self.escala = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        except Exception:
            self.escala = 1.0
        self.root.geometry("%dx%d" % (int(980 * self.escala), int(640 * self.escala)))

        self.fila = queue.Queue()
        self.proc = None
        self.parar_flag = threading.Event()
        self.rodando = False
        # Estado da busca do Jira (independente do self.rodando/self.proc dos
        # specs Cypress — pode-se buscar do Jira enquanto uma suíte roda).
        self.jira_dir = _carregar_pasta_jira() or (
            PASTA_JIRA_PADRAO if os.path.isdir(PASTA_JIRA_PADRAO) else None)
        self.proc_jira = None
        self.rodando_jira = False
        self.jira_pausado = False
        # Sem o toggle On/Off na tela (removido a pedido do Celso), a feature
        # fica sempre ligada — ignora qualquer False salvo de uma sessão
        # anterior (de quando o toggle ainda existia), senão o botão "Criar
        # Automação" ficaria travado desabilitado sem jeito de reativar.
        self.automation_habilitado = True
        self.pasta_modelo_jira = _carregar_pasta_modelo_jira()
        self._jira_rascunhos_antes = set()
        self.iid_por_spec = {}
        self.spec_por_iid = {}
        self.pastas_iids = set()
        self.status_por_spec = {}   # spec -> status_key
        self.spec_inicio = {}       # spec -> time.time() de quando começou a rodar
        self.tempo_por_spec = {}    # spec -> tempo formatado (exibido na coluna)
        self.motivo_por_spec = {}   # spec -> explicação da falha em PT-BR (ver traduzir_erro),
                                    # exibida como tooltip na árvore e na Home (item 4 do redesign)
        self.sugestao_por_spec = {}  # spec -> sugestão de próximo passo (ver sugerir_proximo_passo)
        self.favoritos = set(_ler_config().get("favoritos", []))  # specs marcados (persistem entre sessões)
        self._tick_ativo = False
        self._inicio_geral = None   # time.time() de quando a execução (lote) começou

        global FONTE, FONTE_BTN, FONTE_NEGRITO, FONTE_ICONE, FONTE_CONSOLE
        FONTE = escolher_fonte(self.root)
        FONTE_BTN = fonte_botao(self.root)
        FONTE_NEGRITO = fonte_negrito(self.root)
        FONTE_ICONE = fonte_icone(self.root)
        FONTE_CONSOLE = fonte_console(self.root)

        # Fundo com gradiente/glow (ver _gerar_fundo) atrás de todo o
        # conteúdo — self._conteudo é onde _montar_ui realmente encaixa a
        # UI, deixando uma margem fina em volta onde o fundo aparece (o
        # Tkinter não tem como deixar frames "transparentes" por cima dele).
        self._MARGEM_FUNDO = int(8 * self.escala)
        self._fundo_canvas = tk.Canvas(self.root, highlightthickness=0, bd=0, bg=PALETA["bg"])
        self._fundo_canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self._fundo_img = None
        self._fundo_tamanho = None
        self._fundo_resize_job = None
        self._conteudo = tk.Frame(self.root, bg=PALETA["bg"])
        self._conteudo.place(x=self._MARGEM_FUNDO, y=self._MARGEM_FUNDO,
                             relwidth=1, relheight=1,
                             width=-2 * self._MARGEM_FUNDO, height=-2 * self._MARGEM_FUNDO)
        self.root.bind("<Configure>", self._agendar_fundo)
        # Busca global (Ctrl+K) — item de "recursos inteligentes" do
        # redesign: acha specs pelo nome e dispara ações comuns (trocar de
        # seção, rodar tudo, criar automação) sem precisar navegar manual.
        self.root.bind_all("<Control-k>", lambda e: self._abrir_busca_global())
        self.root.bind_all("<Control-K>", lambda e: self._abrir_busca_global())
        # Ctrl+N — vai pra seção "Criar Testes" (atalho de "novo teste").
        # Ctrl+Enter — executa selecionados (ou tudo, se nada selecionado).
        self.root.bind_all("<Control-n>", lambda e: self._mostrar_tela("criador"))
        self.root.bind_all("<Control-N>", lambda e: self._mostrar_tela("criador"))
        self.root.bind_all("<Control-Return>", lambda e: self._atalho_executar())

        self._aplicar_tema()
        self._montar_ui()
        self._agendar_fundo()
        self._atualizar_dica()
        self._popular_specs()
        if projeto.dir is None:
            self.btn_play_sel.set_state("disabled")
            self.btn_play_all.set_state("disabled")
            self.root.after(200, self._trocar_projeto)
        self.root.after(120, self._drenar_fila)

    # ---------- Fundo (gradiente/glow) ----------
    def _agendar_fundo(self, _event=None):
        """Debounce do redesenho do fundo — só recalcula o gradiente/blur
        quando o tamanho da janela para de mudar por 150ms, evitando refazer
        o blur do Pillow a cada pixel de um resize arrastado."""
        if self._fundo_resize_job:
            self.root.after_cancel(self._fundo_resize_job)
        self._fundo_resize_job = self.root.after(150, self._desenhar_fundo)

    def _desenhar_fundo(self):
        self._fundo_resize_job = None
        w, h = self.root.winfo_width(), self.root.winfo_height()
        if w < 2 or h < 2:
            return
        chave = (w, h, TEMA_ESCURO)
        if self._fundo_tamanho == chave:
            return
        self._fundo_tamanho = chave
        if not _PIL_OK:
            self._fundo_canvas.configure(bg=PALETA["bg"])
            return
        img = _gerar_fundo(w, h, TEMA_ESCURO)
        self._fundo_img = ImageTk.PhotoImage(img)  # guarda ref — Tk não segura sozinho
        self._fundo_canvas.delete("all")
        self._fundo_canvas.create_image(0, 0, anchor="nw", image=self._fundo_img)

    # ---------- Tema ----------
    def _aplicar_tema(self):
        self.root.configure(bg=PALETA["bg"])
        st = ttk.Style()
        try:
            st.theme_use("clam")  # permite customização de cores
        except tk.TclError:
            pass
        st.configure(".", background=PALETA["bg"], foreground=PALETA["texto"], font=(FONTE, 10))
        st.configure("TFrame", background=PALETA["bg"])
        st.configure("TPanedwindow", background=PALETA["bg"])
        st.configure("TLabel", background=PALETA["bg"], foreground=PALETA["texto"])
        st.configure("Muted.TLabel", background=PALETA["bg"], foreground=PALETA["muted"])
        # Variantes "Card" — mesmos estilos, mas com fundo branco (para uso
        # dentro de um Card, ver classe Card): evita frames/labels ttk
        # mostrando o cinza da janela por trás, destoando do card branco.
        st.configure("Card.TFrame", background=PALETA["surface"])
        st.configure("Card.TLabel", background=PALETA["surface"], foreground=PALETA["texto"])
        st.configure("CardMuted.TLabel", background=PALETA["surface"], foreground=PALETA["muted"])
        # Cabeçalho (faixa azul)
        st.configure("Header.TFrame", background=PALETA["header"])
        st.configure("Header.TLabel", background=PALETA["header"], foreground=PALETA["header_txt"])
        st.configure("HeaderHint.TLabel", background=PALETA["header"], foreground=PALETA["muted"])
        # Campo de texto
        st.configure("TEntry", fieldbackground=PALETA["surface"], foreground=PALETA["texto"], padding=4)
        # Botões — secundário (cinza) e primário (azul)
        st.configure("TButton", background=PALETA["cinza"], foreground="#ffffff",
                     borderwidth=0, focusthickness=0, padding=(12, 6))
        st.map("TButton",
               background=[("active", PALETA["cinza_hover"]), ("disabled", "#aeb6bf")],
               foreground=[("disabled", "#eef1f5")])
        st.configure("Primary.TButton", background=PALETA["azul"], foreground="#ffffff", padding=(14, 6))
        st.map("Primary.TButton",
               background=[("active", PALETA["azul_hover"]), ("disabled", "#9db8e8")])
        st.configure("Stop.TButton", background="#b23b3b", foreground="#ffffff")
        st.map("Stop.TButton", background=[("active", "#8f2f2f"), ("disabled", "#d9b3b3")])
        # Tabela — sem borda própria (quem desenha a borda arredondada é o
        # Card ao redor, ver classe Card e _montar_ui).
        st.configure("Treeview", background=PALETA["surface"], fieldbackground=PALETA["surface"],
                     foreground=PALETA["texto"], rowheight=int(32 * getattr(self, "escala", 1.0)),
                     borderwidth=0, relief="flat")
        st.configure("Treeview.Heading", background=PALETA["header"], foreground=PALETA["header_txt"],
                     relief="flat", padding=6, font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1]))
        st.map("Treeview.Heading", background=[("active", PALETA["azul"])],
               foreground=[("active", "#ffffff")])
        st.map("Treeview", background=[("selected", PALETA["sel"])], foreground=[("selected", PALETA["texto"])])
        # Scrollbars finas recoloridas (trilha no tom do painel, thumb sutil,
        # azul no hover) e barra de progresso do dashboard, no espírito do
        # resto da UI (o tema "clam" é o único que aceita essas cores no ttk).
        st.configure("Vertical.TScrollbar", background=PALETA["borda"], troughcolor=PALETA["header"],
                     bordercolor=PALETA["header"], arrowcolor=PALETA["muted"], relief="flat", width=10)
        st.map("Vertical.TScrollbar", background=[("active", PALETA["azul"])])
        st.configure("Horizontal.TProgressbar", background=PALETA["azul"], troughcolor=PALETA["header"],
                     bordercolor=PALETA["header"], lightcolor=PALETA["azul"], darkcolor=PALETA["azul"])

    # ---------- UI ----------
    def _montar_ui(self):
        # Faixa de cabeçalho — logo (emoji, mesmo padrão de ícones já usado
        # no app, ver STATUS_ICONE — evita depender de um glifo Segoe Fluent
        # não verificado) + título "Automação de Testes" + subtítulo
        # "Analista de Testes Automatizados" (pedido explícito do Celso).
        header = ttk.Frame(self._conteudo, style="Header.TFrame", padding=(16, 12))
        header.pack(fill="x")
        titulo_frame = ttk.Frame(header, style="Header.TFrame")
        titulo_frame.grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(titulo_frame, text="Automação de Testes",
                  style="Header.TLabel",
                  font=(FONTE_BTN[0], 16, FONTE_BTN[1])).pack(anchor="w")
        ttk.Label(titulo_frame, text="Analista de Testes Automatizados",
                  style="HeaderHint.TLabel",
                  font=(FONTE, 10)).pack(anchor="w")
        # Projeto de automação — aponta a GUI para qualquer projeto Cypress.
        ttk.Label(header, text="Projeto:", style="Header.TLabel").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.projeto_var = tk.StringVar(value=projeto.dir or "(nenhum projeto selecionado)")
        self.projeto_entry = ttk.Entry(header, textvariable=self.projeto_var, state="readonly")
        self.projeto_entry.grid(row=1, column=1, sticky="we", padx=6, pady=(8, 0))
        RoundedButton(header, text="Procurar…", command=self._trocar_projeto,
                      bg_canvas=PALETA["header"]).grid(row=1, column=2, pady=(8, 0), padx=(0, 6))
        RoundedButton(header, text="Limpar", command=self._limpar_projeto,
                      icon=ICONE_VASSOURA, bg_canvas=PALETA["header"]).grid(row=1, column=3, pady=(8, 0))
        # Preenche credenciais (cypress.env.json) e URLs de ambiente
        # (cypress/environments/) do projeto atual direto pela UI — pra quem
        # só usa o Runner, sem precisar abrir o VSCode (ver _abrir_config_projeto).
        RoundedButton(header, text="Configurar projeto", command=lambda: self._abrir_config_projeto(),
                      bg_canvas=PALETA["header"]).grid(row=1, column=4, pady=(8, 0), padx=(6, 0))
        # Busca global (Ctrl+K) continua funcionando pelo atalho de teclado
        # (ver bind_all no __init__) — só o botão de clique foi retirado da
        # tela, por pedido do Celso.
        # Toggle Claro/Escuro no canto superior direito da tela (pedido do
        # Celso — antes ficava embaixo de "Configurar projeto"). Botão
        # normal (não mais um toggle pill — Celso achou que não ficou legal
        # num teste anterior), com ícone sol/lua + texto do tema ATUAL.
        # _alternar_tema desfaz o flip visual se o clique for bloqueado
        # (execução em andamento).
        self.btn_tema = RoundedButton(
            header, text=("Escuro" if TEMA_ESCURO else "Claro"),
            icon=(ICONE_LUA if TEMA_ESCURO else ICONE_SOL),
            command=self._alternar_tema, bg_canvas=PALETA["header"])
        self.btn_tema.grid(row=0, column=4, sticky="ne", pady=(0, 0))
        header.columnconfigure(1, weight=1)

        # Dica de contexto (atualizada conforme o projeto exija ou não o cookie).
        self.dica_var = tk.StringVar(value="")
        ttk.Label(header, style="HeaderHint.TLabel", textvariable=self.dica_var
                  ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))

        def _grupo_botoes(parent):
            """Caixa arredondada (mesmo raio dos próprios botões) que agrupa
            um conjunto de botões por função — puramente visual."""
            grupo = GroupBox(parent, bg_janela=PALETA["bg"], radius=14, respiro=6)
            return grupo

        # ---------- Sidebar + workspace: Executor / Criar Testes ----------
        # Separa os dois agentes em seções próprias (item 1 do redesign
        # pedido pelo Celso): antes "Executar specs" e "Criar Automação
        # (Jira)" competiam na mesma tela; agora cada um vira uma seção
        # navegável por um menu lateral fixo, reduzindo a carga cognitiva de
        # quem abre o app pela 1ª vez. self._tela_atual sobrevive a
        # _reconstruir_ui (troca de tema) — só é inicializado da 1ª vez.
        corpo = tk.Frame(self._conteudo, bg=PALETA["bg"])
        corpo.pack(fill="both", expand=True)

        sidebar = tk.Frame(corpo, bg=PALETA["header"], width=int(176 * self.escala))
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        workspace = tk.Frame(corpo, bg=PALETA["bg"])
        workspace.pack(side="left", fill="both", expand=True)

        nav_container = tk.Frame(sidebar, bg=PALETA["header"])
        nav_container.pack(fill="x", pady=(18, 0), padx=12)
        if not hasattr(self, "_tela_atual"):
            self._tela_atual = "home"  # landing page — item 2 do redesign

        tela_home = tk.Frame(workspace, bg=PALETA["bg"])
        tela_executor = tk.Frame(workspace, bg=PALETA["bg"])
        tela_criador = tk.Frame(workspace, bg=PALETA["bg"])
        tela_favoritos = tk.Frame(workspace, bg=PALETA["bg"])
        tela_historico = tk.Frame(workspace, bg=PALETA["bg"])
        tela_relatorios = tk.Frame(workspace, bg=PALETA["bg"])
        self._telas = {"home": tela_home, "executor": tela_executor, "criador": tela_criador,
                       "favoritos": tela_favoritos, "historico": tela_historico,
                       "relatorios": tela_relatorios}

        def _redesenhar_nav():
            for w in nav_container.winfo_children():
                w.destroy()
            # Ícones = glifos já verificados da fonte Segoe Fluent Icons
            # (ICONE_PLAY/ICONE_BUSCA, os mesmos usados nos botões Play e
            # Criar Automação) — emoji solto ("🧪") não renderiza direito
            # nessa fonte, vira tofu (visto no teste visual). Sem ícone
            # verificado pras seções novas — ficam só com texto.
            itens = [("home", "Home", None),
                     ("executor", "Executor", ICONE_PLAY),
                     ("criador", "Criar Testes", ICONE_CONSTRUCAO),
                     ("favoritos", "Favoritos", None),
                     ("historico", "Histórico", None),
                     ("relatorios", "Relatórios", None)]
            for chave, texto, icone in itens:
                ativo = chave == self._tela_atual
                btn = RoundedButton(
                    nav_container, text=texto, icon=icone,
                    command=lambda c=chave: self._mostrar_tela(c),
                    bg=(PALETA["azul"] if ativo else PALETA["header"]),
                    bg_hover=(PALETA["azul_hover"] if ativo else PALETA["sel"]),
                    fg=("#ffffff" if ativo else PALETA["texto"]),
                    border=(PALETA["azul"] if ativo else PALETA["borda"]),
                    bg_canvas=PALETA["header"], padx=14, pady=10)
                btn.pack(fill="x", pady=(0, 8))
        self._redesenhar_nav = _redesenhar_nav

        def _mostrar_tela(nome):
            self._tela_atual = nome
            for chave, frame in self._telas.items():
                if chave == nome:
                    frame.pack(fill="both", expand=True)
                else:
                    frame.pack_forget()
            self._redesenhar_nav()
            if nome == "home":
                # Recalcula "últimas execuções"/"rascunhos pendentes" toda
                # vez que a Home é aberta — dados mudam com o uso (rodar
                # specs, buscar no Jira), não só na primeira montagem da UI.
                self._redesenhar_home()
            elif nome == "favoritos":
                self._redesenhar_favoritos()
            elif nome == "historico":
                self._redesenhar_historico()
            elif nome == "relatorios":
                self._redesenhar_relatorios()
        self._mostrar_tela = _mostrar_tela

        # ===================== Tela "Home" =====================
        # Landing page (item 2 do redesign pedido pelo Celso): 2 cards
        # grandes com o verbo de ação ("Executar"/"Criar") pra quem abre o
        # app pela 1ª vez decidir em segundos o que fazer, sem precisar
        # entender a sidebar antes. Abaixo, um resumo do que já aconteceu
        # (últimas execuções, rascunhos pendentes do Automation).
        home_pad = ttk.Frame(tela_home, padding=(28, 24))
        home_pad.pack(fill="both", expand=True)
        ttk.Label(home_pad, text="O que você quer fazer?",
                  font=(FONTE_NEGRITO[0], 18, FONTE_NEGRITO[1])).pack(anchor="w")
        ttk.Label(home_pad, foreground=PALETA["muted"], font=(FONTE, 10),
                  text="Escolha uma ação abaixo — dá pra trocar de seção a "
                       "qualquer momento pela barra lateral."
                  ).pack(anchor="w", pady=(2, 20))

        cards_linha = ttk.Frame(home_pad)
        cards_linha.pack(fill="x")

        def _card_acao(parent, titulo, subtitulo, icone, tela_destino, cor, cor_hover):
            bloco = tk.Frame(parent, bg=PALETA["bg"])
            RoundedButton(bloco, text=titulo, icon=icone,
                          command=lambda: self._mostrar_tela(tela_destino),
                          bg=cor, bg_hover=cor_hover, fg="#ffffff", border=cor,
                          bg_canvas=PALETA["bg"], padx=28, pady=20,
                          font=(FONTE_BTN[0], 13, FONTE_BTN[1])).pack(anchor="w")
            ttk.Label(bloco, text=subtitulo, foreground=PALETA["muted"],
                      font=(FONTE, 9), wraplength=220, justify="left"
                      ).pack(anchor="w", pady=(8, 0))
            return bloco

        _card_acao(cards_linha, "Executar testes",
                   "Rodar specs Cypress, acompanhar o log e ver o resultado.",
                   ICONE_PLAY, "executor", PALETA["azul"], PALETA["azul_hover"]
                   ).pack(side="left", padx=(0, 32))
        _card_acao(cards_linha, "Criar Testes",
                   "Buscar chamados novos no Jira e gerar rascunhos de teste.",
                   ICONE_CONSTRUCAO, "criador", PALETA["roxo"], PALETA["roxo_hover"]
                   ).pack(side="left")

        ttk.Separator(home_pad, orient="horizontal").pack(fill="x", pady=(28, 16))

        self._home_dinamico = ttk.Frame(home_pad)
        self._home_dinamico.pack(fill="both", expand=True)

        def _redesenhar_home():
            for w in self._home_dinamico.winfo_children():
                w.destroy()
            # Linha de cima: 2 colunas (Últimas execuções / Rascunhos). As
            # Estatísticas vão numa faixa PRÓPRIA embaixo, largura toda —
            # 3 colunas lado a lado ficavam espremidas na largura padrão da
            # janela (texto cortado na borda, visto no teste visual).
            linha_topo = ttk.Frame(self._home_dinamico)
            linha_topo.pack(fill="x")
            col_exec = ttk.Frame(linha_topo)
            col_exec.pack(side="left", fill="both", expand=True, anchor="n")
            col_jira = ttk.Frame(linha_topo)
            col_jira.pack(side="left", fill="both", expand=True, anchor="n", padx=(32, 0))
            ttk.Separator(self._home_dinamico, orient="horizontal").pack(fill="x", pady=(20, 16))
            col_stats = ttk.Frame(self._home_dinamico)
            col_stats.pack(fill="x", anchor="n")

            ttk.Label(col_exec, text="Últimas execuções",
                      font=(FONTE_NEGRITO[0], 11, FONTE_NEGRITO[1])).pack(anchor="w", pady=(0, 6))
            recentes = [(spec, st) for spec, st in self.status_por_spec.items() if st != "—"]
            if not recentes:
                ttk.Label(col_exec, foreground=PALETA["muted"], font=(FONTE, 9),
                          text="Nenhum teste rodado ainda nesta sessão."
                          ).pack(anchor="w")
            else:
                for spec, status in recentes[-5:][::-1]:
                    nome_spec = spec.split("/")[-1]
                    fg, _bg = STATUS_CORES.get(status, (PALETA["texto"], PALETA["surface"]))
                    linha = ttk.Frame(col_exec)
                    linha.pack(fill="x", pady=2)
                    cabeca = ttk.Frame(linha)
                    cabeca.pack(fill="x")
                    lbl_icone = ttk.Label(cabeca, text=STATUS_ICONE.get(status, status),
                                          foreground=fg, font=(FONTE, 9))
                    lbl_icone.pack(side="left")
                    lbl_nome = ttk.Label(cabeca, text=f"  {nome_spec}", font=(FONTE, 9))
                    lbl_nome.pack(side="left")
                    # Histórico clicável (item "médio impacto" do redesign) —
                    # clicar num item recente já leva pro Executor com aquele
                    # spec selecionado/focado na árvore, sem precisar navegar
                    # e procurar manualmente.
                    for widget in (cabeca, lbl_icone, lbl_nome):
                        widget.configure(cursor="hand2")
                        widget.bind("<Button-1>", lambda _e, s=spec: self._selecionar_spec_e_focar(s))
                    # Explicação em PT-BR da falha, direto na Home (item 4 do
                    # redesign) — evita ter que abrir o log/Executor só pra
                    # entender por que um teste falhou.
                    motivo = self.motivo_por_spec.get(spec)
                    if status in ("Failed", "Error") and motivo:
                        ttk.Label(linha, text=f"    {motivo}", foreground=PALETA["muted"],
                                  font=(FONTE, 8), wraplength=280, justify="left"
                                  ).pack(anchor="w")

            ttk.Label(col_jira, text="Rascunhos pendentes (Automation)",
                      font=(FONTE_NEGRITO[0], 11, FONTE_NEGRITO[1])).pack(anchor="w", pady=(0, 6))
            if self.jira_dir and os.path.isdir(self.jira_dir):
                pendentes = self._rascunhos_jira(self.jira_dir)
                if pendentes:
                    pasta_drafts = _pasta_drafts_texto(self.jira_dir)
                    ttk.Label(col_jira, foreground=PALETA["amarelo"], font=(FONTE, 9),
                              text=f"🆕 {len(pendentes)} rascunho(s) em {pasta_drafts} "
                                   "aguardando revisão."
                              ).pack(anchor="w")
                else:
                    ttk.Label(col_jira, foreground=PALETA["muted"], font=(FONTE, 9),
                              text="Nenhum rascunho pendente."
                              ).pack(anchor="w")
            else:
                ttk.Label(col_jira, foreground=PALETA["muted"], font=(FONTE, 9),
                          text="Nenhuma busca do Automation ainda — use "
                               "\"Criar Testes\" na barra lateral."
                          ).pack(anchor="w")

            # Estatísticas (item "baixo impacto" do redesign) — taxa de
            # sucesso e specs mais instáveis, calculadas do histórico
            # persistido entre sessões (ver _registrar_execucao), não só do
            # que rodou nesta sessão.
            ttk.Label(col_stats, text="Estatísticas",
                      font=(FONTE_NEGRITO[0], 11, FONTE_NEGRITO[1])).pack(anchor="w", pady=(0, 6))
            historico = _carregar_historico()
            if not historico:
                ttk.Label(col_stats, foreground=PALETA["muted"], font=(FONTE, 9),
                          text="Sem histórico ainda — rode alguns testes "
                               "pra ver estatísticas aqui."
                          ).pack(anchor="w")
            else:
                linha_stats = ttk.Frame(col_stats)
                linha_stats.pack(fill="x")
                stat_taxa = ttk.Frame(linha_stats)
                stat_taxa.pack(side="left", fill="both", expand=True, anchor="n")
                stat_flaky = ttk.Frame(linha_stats)
                stat_flaky.pack(side="left", fill="both", expand=True, anchor="n", padx=(32, 0))

                total = len(historico)
                passou = sum(1 for r in historico if r.get("status") == "Passed")
                taxa = round(100 * passou / total)
                ttk.Label(stat_taxa, font=(FONTE, 9),
                          text=f"Taxa de sucesso (últimas {total} execuções): {taxa}%"
                          ).pack(anchor="w")

                por_spec = {}
                for r in historico:
                    por_spec.setdefault(r.get("spec"), []).append(r.get("status"))
                instaveis = [(spec, stats) for spec, stats in por_spec.items()
                             if len(set(stats)) > 1 and "Passed" in stats
                             and any(s in ("Failed", "Error") for s in stats)]
                instaveis.sort(key=lambda item: sum(
                    1 for s in item[1] if s in ("Failed", "Error")) / len(item[1]), reverse=True)
                ttk.Label(stat_flaky, text="Specs mais instáveis (flaky)",
                          font=(FONTE_NEGRITO[0], 9, FONTE_NEGRITO[1])).pack(anchor="w")
                if not instaveis:
                    ttk.Label(stat_flaky, foreground=PALETA["muted"], font=(FONTE, 9),
                              text="Nenhuma — os specs rodados sempre deram "
                                   "o mesmo resultado."
                              ).pack(anchor="w")
                else:
                    for spec, stats in instaveis[:3]:
                        nome_spec = spec.split("/")[-1] if spec else "?"
                        falhas = sum(1 for s in stats if s in ("Failed", "Error"))
                        ttk.Label(stat_flaky, foreground=PALETA["amarelo"], font=(FONTE, 9),
                                  text=f"⚠️  {nome_spec} — falhou {falhas}/{len(stats)}x"
                                  ).pack(anchor="w")
        self._redesenhar_home = _redesenhar_home

        # ===================== Tela "Executor" =====================
        botoes = ttk.Frame(tela_executor, padding=(10, 10))
        botoes.pack(fill="x")
        linha1 = ttk.Frame(botoes)  # bg da própria janela (TFrame padrão)
        linha1.pack(fill="x")
        linha2 = ttk.Frame(botoes)
        linha2.pack(fill="x", pady=(8, 0))

        # Linha 1, grupo "Execução": rodar/parar specs. Cor por papel (pedido
        # do Celso no redesign): Play tudo = azul sólido (ação principal),
        # Play selecionados = roxo sólido (ação secundária de destaque),
        # Parar = outline vermelho (já fica cinza sozinho quando desabilitado
        # — ver RoundedButton._desenhar, então "cinza parado / vermelho
        # rodando" já sai de graça do estado disabled/normal existente).
        grupo_exec = _grupo_botoes(linha1)
        grupo_exec.pack(side="left")
        self.btn_play_sel = RoundedButton(grupo_exec.corpo, text="Play (selecionados)", command=self.play_selecionados,
                                          icon=ICONE_PLAY, bg=PALETA["roxo"], bg_hover=PALETA["roxo_hover"],
                                          fg="#ffffff", border=PALETA["roxo"], bg_canvas=PALETA["surface"], pady=13)
        self.btn_play_sel.pack(side="left", padx=(0, 4))
        self.btn_play_all = RoundedButton(grupo_exec.corpo, text="Play tudo", command=self.play_tudo,
                                          icon=ICONE_PLAY, bg=PALETA["azul"], bg_hover=PALETA["azul_hover"],
                                          fg="#ffffff", border=PALETA["azul"], bg_canvas=PALETA["surface"], pady=13)
        self.btn_play_all.pack(side="left", padx=4)
        self.btn_parar = RoundedButton(grupo_exec.corpo, text="Parar", command=self.parar, state="disabled",
                                       icon=ICONE_STOP, fg=PALETA["stop"], border=PALETA["stop"],
                                       bg_hover=PALETA["stop_bg_hover"], bg_canvas=PALETA["surface"], pady=13)
        self.btn_parar.pack(side="left", padx=(4, 0))

        # Linha 1, grupo "Specs": recarregar a lista/árvore de specs — outline
        # azul (mais discreto que os Play, é uma ação de apoio).
        grupo_specs = _grupo_botoes(linha1)
        grupo_specs.pack(side="left", padx=(10, 0))
        RoundedButton(grupo_specs.corpo, text="Recarregar specs", command=self._popular_specs,
                     icon=ICONE_REFRESH, fg=PALETA["azul"], border=PALETA["azul"],
                     bg_canvas=PALETA["surface"], pady=13).pack(side="left", padx=(0, 4))
        RoundedButton(grupo_specs.corpo, text="Executar por Tag", command=self._executar_por_tag,
                     bg_canvas=PALETA["surface"], pady=13).pack(side="left")

        self.resumo_var = tk.StringVar(value="")
        ttk.Label(linha1, textvariable=self.resumo_var,
                  font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1])).pack(side="right", padx=(0, 4))

        # Linha 2, grupo "Log": limpar o log (outline transparente/neutro) e
        # abrir a pasta de evidências arquivadas (outline azul).
        grupo_log = _grupo_botoes(linha2)
        grupo_log.pack(side="left")
        RoundedButton(grupo_log.corpo, text="Limpar log", icon=ICONE_VASSOURA,
                     command=lambda: self.log_txt.delete("1.0", "end"),
                     bg_canvas=PALETA["surface"], pady=13).pack(side="left", padx=(0, 4))
        RoundedButton(grupo_log.corpo, text="Abrir evidências", command=self._abrir_pasta_evidencias,
                     icon=ICONE_FOLDER, fg=PALETA["azul"], border=PALETA["azul"],
                     bg_canvas=PALETA["surface"], pady=13).pack(side="left", padx=(4, 0))
        # Drawer: esconde/mostra o painel do log — a tabela de specs ganha o
        # espaço todo quando o log não é necessário (item "melhorias de UX"
        # do redesign). Estado (self._log_visivel) sobrevive a _reconstruir_ui
        # (troca de tema) porque só é inicializado na 1ª vez, igual _tela_atual.
        if not hasattr(self, "_log_visivel"):
            self._log_visivel = True
        self.btn_toggle_log = RoundedButton(
            grupo_log.corpo, text=("Ocultar log" if self._log_visivel else "Mostrar log"),
            command=self._alternar_log, bg_canvas=PALETA["surface"], pady=13)
        self.btn_toggle_log.pack(side="left", padx=(4, 0))

        # Split horizontal: (esquerda = tabela de specs) e (direita = log)
        self._split = split = ttk.Panedwindow(tela_executor, orient="horizontal")
        split.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        # Tabela de specs (agrupada por pasta) — dentro de um Card branco.
        # A evidência (print) do spec selecionado vira uma linha compacta no
        # rodapé deste mesmo Card (ver _mostrar_print), não um painel à parte
        # — assim a tabela usa o espaço todo quando não há print pra mostrar.
        esq_card = Card(split, bg_janela=PALETA["bg"])
        esq = esq_card.corpo

        # Busca/filtro por nome do spec — filtra a tabela ao digitar.
        busca = ttk.Frame(esq, style="Card.TFrame")
        busca.pack(fill="x", padx=8, pady=(8, 4))
        ttk.Label(busca, text="Filtro:", style="Card.TLabel",
                 font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1])).pack(side="left", padx=(2, 4))
        if FONTE_ICONE:
            ttk.Label(busca, text=ICONE_BUSCA, style="CardMuted.TLabel",
                     font=(FONTE_ICONE, 12)).pack(side="left", padx=(0, 6))
        # Caixa com borda 1px que acende em azul no foco (tk.Entry puro em
        # vez de ttk.Entry — dá controle total de cor, o ttk não deixa
        # recolorir a borda por instância) + texto de placeholder cinza
        # quando vazio/sem foco (ver _foco_busca_in/_foco_busca_out).
        self._caixa_busca = tk.Frame(busca, bg=PALETA["borda"])
        self._caixa_busca.pack(side="left", fill="x", expand=True)
        self.filtro_var = tk.StringVar(value="")
        self.filtro_var.trace_add("write", self._aplicar_filtro)
        self.filtro_entry = tk.Entry(self._caixa_busca, textvariable=self.filtro_var,
                                     bg=PALETA["surface"], fg=PALETA["texto"],
                                     insertbackground=PALETA["texto"], relief="flat", bd=0,
                                     font=(FONTE, 10))
        self.filtro_entry.pack(fill="both", expand=True, padx=1, pady=1, ipady=4)
        self.filtro_entry.bind("<FocusIn>", self._foco_busca_in)
        self.filtro_entry.bind("<FocusOut>", self._foco_busca_out)
        self._buscando_placeholder = False
        self._mostrar_placeholder_busca()

        # Linha compacta de evidência (print do spec selecionado) — fica no
        # rodapé do card, mas só aparece quando o spec tem print (ver
        # _mostrar_print). Empacotada ANTES da tabela pra reservar o pedaço
        # de baixo; quando escondida (grid/pack_forget), a tabela acima
        # aproveita o espaço todo.
        self.evid_row = ttk.Frame(esq, style="Card.TFrame")
        self._evid_row_pack_opts = dict(side="bottom", fill="x", padx=10, pady=(0, 8))
        self.evid_thumb = tk.Label(self.evid_row, bg="#1e2124", highlightthickness=0,
                                   cursor="hand2")
        self.evid_thumb.pack(side="left")
        self.evid_thumb.bind("<Button-1>", lambda _e: self._abrir_print_atual())
        info = ttk.Frame(self.evid_row, style="Card.TFrame")
        info.pack(side="left", fill="x", expand=True, padx=(8, 8))
        self.preview_cap = tk.StringVar(value="")
        ttk.Label(info, textvariable=self.preview_cap, style="CardMuted.TLabel",
                 wraplength=200).pack(anchor="w")
        self.btn_abrir_print = RoundedButton(self.evid_row, text="Ver print",
                                             command=self._abrir_print_atual,
                                             state="disabled", padx=14, pady=8,
                                             bg_canvas=PALETA["surface"])
        self.btn_abrir_print.pack(side="right")
        self._print_atual = None   # caminho do png atualmente exibido
        self._preview_img = None  # mantém referência da thumbnail (evita GC)
        # ttk.Separator acima da linha, só some junto com ela.
        self.evid_sep = ttk.Separator(esq, orient="horizontal")

        tabela = ttk.Frame(esq, style="Card.TFrame")
        tabela.pack(side="top", fill="both", expand=True)
        cols = ("status", "tempo")
        self.tree = ttk.Treeview(tabela, columns=cols, show="tree headings", selectmode="extended", height=14)
        self.tree.heading("#0", text="Spec")
        self.tree.heading("status", text="Status")
        self.tree.heading("tempo", text="Tempo")
        self.tree.column("#0", width=int(340 * self.escala), anchor="w")
        self.tree.column("status", width=int(120 * self.escala), anchor="center")
        self.tree.column("tempo", width=int(100 * self.escala), anchor="center")
        vs = ttk.Scrollbar(tabela, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=6)
        vs.pack(side="right", fill="y", pady=6, padx=(0, 6))
        for st_nome, (fg, bg) in STATUS_CORES.items():
            self.tree.tag_configure(st_nome, foreground=fg, background=bg)
        self.tree.tag_configure("pasta", font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1]),
                                 background=PALETA["bg"], foreground=PALETA["texto"])
        # Hover de linha (a Treeview não tem isso nativamente) — a tag
        # "hover" é adicionada/removida por cima da tag de status conforme o
        # mouse se move, sem mexer na seleção nem no agrupamento por pasta.
        self.tree.tag_configure("hover", background=PALETA["sel"])
        self.tree.bind("<Motion>", self._hover_specs)
        self.tree.bind("<Leave>", lambda _e: self._limpar_hover_specs())
        self.tree.bind("<<TreeviewSelect>>", self._on_select_spec)
        self.tree.bind("<Button-3>", self._menu_contexto_spec)

        split.add(esq_card, weight=3)

        # Log — na lateral, ao lado da tabela de specs, também num Card.
        self._dir_card = dir_card = Card(split, bg_janela=PALETA["bg"])
        dir_ = dir_card.corpo
        ttk.Label(dir_, text="Log", style="Card.TLabel",
                 font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1])).pack(anchor="w", padx=10, pady=(8, 4))
        self.log_txt = tk.Text(dir_, wrap="word", bg=PALETA["log_bg"], fg=PALETA["log_fg"],
                               insertbackground=PALETA["log_fg"], relief="flat", borderwidth=0,
                               highlightthickness=0, font=(FONTE_CONSOLE, 10))
        # Tags de nível — cores de marca (azul/verde/amarelo/vermelho), no
        # espírito do console do VS Code. _log() só aplica uma tag quando
        # chamado com nivel=... (ver método); sem isso, continua neutro.
        self.log_txt.tag_configure("info", foreground=PALETA["azul"])
        self.log_txt.tag_configure("success", foreground=PALETA["verde"])
        self.log_txt.tag_configure("warning", foreground=PALETA["amarelo"])
        self.log_txt.tag_configure("error", foreground=PALETA["stop"])
        vl = ttk.Scrollbar(dir_, orient="vertical", command=self.log_txt.yview)
        self.log_txt.configure(yscrollcommand=vl.set)
        self.log_txt.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=(0, 10))
        vl.pack(side="right", fill="y", pady=(0, 10), padx=(0, 10))
        if self._log_visivel:
            split.add(dir_card, weight=2)

        # Dashboard (barra de métricas) + barra de progresso — pedido no
        # redesign, fica sempre visível embaixo do split. Atualizado ao vivo
        # (ver _atualizar_dashboard), não só no fim da execução como o
        # resumo_var de texto.
        dash = GroupBox(tela_executor, bg_janela=PALETA["bg"], radius=14, respiro=8)
        dash.pack(fill="x", padx=10, pady=(0, 10))
        dash_linha = ttk.Frame(dash.corpo, style="Card.TFrame")
        dash_linha.pack(fill="x")
        self._dash_vars = {}
        specs_dash = [
            ("total", "📋", "Total Specs", PALETA["texto"]),
            ("selecionadas", "☑️", "Selecionadas", PALETA["texto"]),
            ("executadas", "▶️", "Executadas", PALETA["texto"]),
            ("passed", "✅", "Passed", PALETA["verde"]),
            ("failed", "❌", "Failed", PALETA["stop"]),
            ("running", "⏳", "Running", PALETA["amarelo"]),
            ("tempo", "⏱️", "Tempo Total", PALETA["azul"]),
        ]
        for chave, icone, rotulo, cor in specs_dash:
            var = tk.StringVar(value="0" if chave != "tempo" else "—")
            self._dash_vars[chave] = var
            celula = ttk.Frame(dash_linha, style="Card.TFrame")
            celula.pack(side="left", expand=True, fill="x", padx=10, pady=4)
            valor_linha = ttk.Frame(celula, style="Card.TFrame")
            valor_linha.pack()
            ttk.Label(valor_linha, text=icone, style="Card.TLabel",
                     font=(FONTE, 13)).pack(side="left", padx=(0, 6))
            ttk.Label(valor_linha, textvariable=var, style="Card.TLabel",
                     font=(FONTE_NEGRITO[0], 15, FONTE_NEGRITO[1]),
                     foreground=cor).pack(side="left")
            ttk.Label(celula, text=rotulo, style="CardMuted.TLabel",
                     font=(FONTE, 8)).pack()

        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_bar = ttk.Progressbar(dash.corpo, orient="horizontal",
                                            mode="determinate", maximum=100,
                                            variable=self.progress_var)
        self.progress_bar.pack(fill="x", padx=4, pady=(0, 4))
        self._atualizar_dashboard()

        # ===================== Tela "Criar Testes" =====================
        # Controles do Automation (agente que busca chamados no Jira e gera
        # rascunhos de teste em _drafts/, dentro da pasta de testes do
        # projeto — cypress/e2e/_drafts/ num projeto Cypress, tests/_drafts/
        # num Playwright, ver _pasta_drafts_texto) — antes ficavam espremidos
        # num grupo à direita da tela de execução; agora ganham a própria
        # seção, com contexto explicado (pra um QA Júnior entender o que o
        # botão faz sem precisar perguntar).
        criador_pad = ttk.Frame(tela_criador, padding=(24, 24))
        criador_pad.pack(fill="both", expand=True, anchor="n")
        ttk.Label(criador_pad, text="Criar Testes (Automation)",
                  font=(FONTE_NEGRITO[0], 18, FONTE_NEGRITO[1])).pack(anchor="w")
        ttk.Label(criador_pad, foreground=PALETA["muted"], justify="left",
                  font=(FONTE, 10),
                  text="Busca chamados novos no Jira e gera rascunhos de teste "
                       "automaticamente em _drafts/, dentro da pasta de testes "
                       "do projeto (Cypress ou Playwright).\n"
                       "Os rascunhos aparecem na aba Executor pra você revisar e rodar."
                  ).pack(anchor="w", pady=(4, 20))

        grupo_integr = _grupo_botoes(criador_pad)
        grupo_integr.pack(anchor="w")
        self.btn_jira = RoundedButton(grupo_integr.corpo, text="Criar Automação", command=self._buscar_jira,
                                      icon=ICONE_BUSCA, fg=PALETA["azul"], border=PALETA["azul"],
                                      bg_canvas=PALETA["surface"], pady=13)
        self.btn_jira.pack(side="left", padx=(0, 4))
        # Parar/Retomar do Automation — MESMO botão, texto muda conforme o
        # estado (ver _alternar_pausa_jira). Suspende/retoma o processo no
        # SO (não mata) — desabilitado enquanto não há busca rodando.
        self.btn_jira_pausar = RoundedButton(
            grupo_integr.corpo, text="Parar", command=self._alternar_pausa_jira,
            icon=ICONE_STOP, fg=PALETA["stop"], border=PALETA["stop"],
            bg_hover=PALETA["stop_bg_hover"], bg_canvas=PALETA["surface"], state="disabled")
        self.btn_jira_pausar.pack(side="left", padx=(4, 0))
        # "Limpar log" fica ao lado do "Parar" (pedido do Celso — antes
        # ficava na linha do label "Log", lá embaixo perto do painel).
        RoundedButton(grupo_integr.corpo, text="Limpar log", icon=ICONE_VASSOURA,
                     command=lambda: self.log_jira_txt.delete("1.0", "end"),
                     bg_canvas=PALETA["surface"], pady=13).pack(side="left", padx=(4, 0))
        # Nota: os botões só-ícone de pasta (sugestão de pasta alvo / pasta-
        # modelo) foram removidos da tela por pedido do Celso — ambos viram
        # automáticos agora: a pasta alvo é sempre perguntada em _buscar_jira
        # e persistida sozinha, e a pasta-modelo (se já tiver sido definida
        # antes) segue usada via self.pasta_modelo_jira/_pasta_projeto_completo,
        # só que sem jeito de trocar pela UI.
        # Toggle On/Off removido da tela por pedido do Celso (item 2) — a
        # feature Automation fica sempre habilitada agora; self.automation_
        # habilitado continua existindo (ver _alternar_automation/_aplicar_
        # estado_automation), só não tem mais controle visual pra desligar.
        self._aplicar_estado_automation()

        # Feedback textual da última busca (quando rodou, quantos rascunhos
        # novos apareceram) — só aparece depois da primeira busca da sessão
        # (ver "jira_fim" em _drenar_fila).
        self.jira_status_var = tk.StringVar(value="")
        ttk.Label(criador_pad, textvariable=self.jira_status_var, foreground=PALETA["muted"]
                  ).pack(anchor="w", pady=(14, 0))

        # Mensagem amigável enquanto a busca roda — some quando termina (ver
        # _buscar_jira/"jira_fim" em _drenar_fila). Pedido do Celso: deixar
        # claro que tá processando, sem precisar abrir o log pra saber.
        self.jira_aguarde_var = tk.StringVar(value="")
        self.lbl_jira_aguarde = ttk.Label(
            criador_pad, textvariable=self.jira_aguarde_var,
            foreground=PALETA["amarelo"], font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1]))
        self.lbl_jira_aguarde.pack(anchor="w", pady=(6, 0))

        # Log dessa busca, direto nesta tela — pedido do Celso (antes só
        # dava pra acompanhar abrindo a aba Executor). Mesmo conteúdo do log
        # principal (ver _log), só que num painel próprio aqui. Botão
        # "Limpar log" fica junto do "Parar" (ver grupo_integr acima).
        ttk.Label(criador_pad, text="Log", font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1])
                  ).pack(anchor="w", pady=(16, 4))
        log_jira_card = Card(criador_pad, bg_janela=PALETA["bg"])
        log_jira_card.pack(fill="both", expand=True)
        self.log_jira_txt = tk.Text(log_jira_card.corpo, wrap="word", height=10,
                                    bg=PALETA["log_bg"], fg=PALETA["log_fg"],
                                    insertbackground=PALETA["log_fg"], relief="flat", borderwidth=0,
                                    highlightthickness=0, font=(FONTE_CONSOLE, 10))
        self.log_jira_txt.tag_configure("info", foreground=PALETA["azul"])
        self.log_jira_txt.tag_configure("success", foreground=PALETA["verde"])
        self.log_jira_txt.tag_configure("warning", foreground=PALETA["amarelo"])
        self.log_jira_txt.tag_configure("error", foreground=PALETA["stop"])
        vl_jira = ttk.Scrollbar(log_jira_card.corpo, orient="vertical", command=self.log_jira_txt.yview)
        self.log_jira_txt.configure(yscrollcommand=vl_jira.set)
        self.log_jira_txt.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=6)
        vl_jira.pack(side="right", fill="y", pady=6, padx=(0, 6))

        # ===================== Tela "Favoritos" =====================
        # Specs marcados com ★ (clique direito na árvore, ver
        # _menu_contexto_spec) — acesso rápido pra quem sempre roda os
        # mesmos specs sem precisar procurar na árvore toda vez.
        fav_pad = ttk.Frame(tela_favoritos, padding=(28, 24))
        fav_pad.pack(fill="both", expand=True, anchor="n")
        ttk.Label(fav_pad, text="Favoritos",
                  font=(FONTE_NEGRITO[0], 18, FONTE_NEGRITO[1])).pack(anchor="w")
        ttk.Label(fav_pad, foreground=PALETA["muted"], font=(FONTE, 10),
                  text="Clique com o botão direito num spec na árvore do "
                       "Executor pra favoritar/desfavoritar."
                  ).pack(anchor="w", pady=(2, 16))
        self._fav_dinamico = ttk.Frame(fav_pad)
        self._fav_dinamico.pack(fill="both", expand=True)

        def _redesenhar_favoritos():
            for w in self._fav_dinamico.winfo_children():
                w.destroy()
            if not self.favoritos:
                ttk.Label(self._fav_dinamico, foreground=PALETA["muted"], font=(FONTE, 10),
                          text="Nenhum favorito ainda."
                          ).pack(anchor="w")
                return
            for spec in sorted(self.favoritos):
                nome_spec = spec.split("/")[-1]
                linha = ttk.Frame(self._fav_dinamico)
                linha.pack(fill="x", pady=4)
                ttk.Label(linha, text=f"★  {nome_spec}", font=(FONTE, 10)).pack(side="left")
                RoundedButton(linha, text="Executar", icon=ICONE_PLAY,
                             command=lambda s=spec: self._iniciar([s]),
                             fg=PALETA["azul"], border=PALETA["azul"],
                             bg_canvas=PALETA["bg"], padx=12, pady=6
                             ).pack(side="left", padx=(10, 4))
                RoundedButton(linha, text="Remover", command=lambda s=spec: self._alternar_favorito(s),
                             bg_canvas=PALETA["bg"], padx=12, pady=6).pack(side="left")
        self._redesenhar_favoritos = _redesenhar_favoritos

        # ===================== Tela "Histórico" =====================
        # Todas as execuções persistidas entre sessões (ver
        # _registrar_execucao) — a Home só mostra as 5 mais recentes DESTA
        # sessão; aqui dá pra ver o histórico completo (até HISTORICO_MAX).
        hist_pad = ttk.Frame(tela_historico, padding=(28, 24))
        hist_pad.pack(fill="both", expand=True)
        ttk.Label(hist_pad, text="Histórico de execuções",
                  font=(FONTE_NEGRITO[0], 18, FONTE_NEGRITO[1])).pack(anchor="w")
        ttk.Label(hist_pad, foreground=PALETA["muted"], font=(FONTE, 10),
                  text="Persistido entre sessões — sobrevive a fechar e "
                       "abrir o app de novo."
                  ).pack(anchor="w", pady=(2, 12))

        hist_card = Card(hist_pad, bg_janela=PALETA["bg"])
        hist_card.pack(fill="both", expand=True)
        cols_hist = ("quando", "status")
        self._tree_historico = ttk.Treeview(hist_card.corpo, columns=cols_hist,
                                            show="tree headings", height=16)
        self._tree_historico.heading("#0", text="Spec")
        self._tree_historico.heading("quando", text="Quando")
        self._tree_historico.heading("status", text="Status")
        self._tree_historico.column("#0", width=int(360 * self.escala), anchor="w")
        self._tree_historico.column("quando", width=int(160 * self.escala), anchor="center")
        self._tree_historico.column("status", width=int(120 * self.escala), anchor="center")
        vs_hist = ttk.Scrollbar(hist_card.corpo, orient="vertical", command=self._tree_historico.yview)
        self._tree_historico.configure(yscrollcommand=vs_hist.set)
        self._tree_historico.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=6)
        vs_hist.pack(side="right", fill="y", pady=6, padx=(0, 6))
        for st_nome, (fg, bg) in STATUS_CORES.items():
            self._tree_historico.tag_configure(st_nome, foreground=fg, background=bg)

        def _redesenhar_historico():
            self._tree_historico.delete(*self._tree_historico.get_children())
            historico = _carregar_historico()
            for registro in reversed(historico):
                spec = registro.get("spec", "?")
                nome_spec = spec.split("/")[-1] if spec else "?"
                status = registro.get("status", "?")
                quando = registro.get("quando", "")
                self._tree_historico.insert(
                    "", "end", text=nome_spec,
                    values=(quando.replace("T", " "), STATUS_ICONE.get(status, status)),
                    tags=(status,))
        self._redesenhar_historico = _redesenhar_historico

        # ===================== Tela "Relatórios" =====================
        # Resumo da última execução (specs Passed/Failed/Skipped, tempo
        # total) + lista dos specs que falharam com motivo/sugestão — junta
        # num só lugar o que hoje fica espalhado entre resumo_var/dashboard/
        # log, pra facilitar levar o resultado pra alguém (ex.: no Jira).
        rel_pad = ttk.Frame(tela_relatorios, padding=(28, 24))
        rel_pad.pack(fill="both", expand=True, anchor="n")
        ttk.Label(rel_pad, text="Relatórios",
                  font=(FONTE_NEGRITO[0], 18, FONTE_NEGRITO[1])).pack(anchor="w")
        ttk.Label(rel_pad, foreground=PALETA["muted"], font=(FONTE, 10),
                  text="Resumo da última execução nesta sessão."
                  ).pack(anchor="w", pady=(2, 16))
        self._rel_dinamico = ttk.Frame(rel_pad)
        self._rel_dinamico.pack(fill="both", expand=True)

        def _redesenhar_relatorios():
            for w in self._rel_dinamico.winfo_children():
                w.destroy()
            resumo = self.resumo_var.get()
            if not resumo:
                ttk.Label(self._rel_dinamico, foreground=PALETA["muted"], font=(FONTE, 10),
                          text="Nenhuma execução concluída ainda nesta sessão."
                          ).pack(anchor="w")
                return
            ttk.Label(self._rel_dinamico, text=resumo,
                      font=(FONTE_NEGRITO[0], 12, FONTE_NEGRITO[1])).pack(anchor="w", pady=(0, 16))
            falhados = [(s, st) for s, st in self.status_por_spec.items()
                       if st in ("Failed", "Error")]
            if falhados:
                ttk.Label(self._rel_dinamico, text="Specs com falha",
                          font=(FONTE_NEGRITO[0], 11, FONTE_NEGRITO[1])).pack(anchor="w", pady=(0, 6))
                for spec, status in falhados:
                    nome_spec = spec.split("/")[-1]
                    bloco = ttk.Frame(self._rel_dinamico)
                    bloco.pack(fill="x", pady=(0, 10))
                    fg, _bg = STATUS_CORES.get(status, (PALETA["stop"], PALETA["surface"]))
                    ttk.Label(bloco, text=f"❌  {nome_spec}", foreground=fg,
                              font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1])).pack(anchor="w")
                    motivo = self.motivo_por_spec.get(spec)
                    if motivo:
                        ttk.Label(bloco, text=motivo, foreground=PALETA["muted"],
                                  font=(FONTE, 9), wraplength=500, justify="left"
                                  ).pack(anchor="w")
                    sugestao = self.sugestao_por_spec.get(spec)
                    if sugestao:
                        ttk.Label(bloco, text=f"💡  {sugestao}", foreground=PALETA["amarelo"],
                                  font=(FONTE, 9), wraplength=500, justify="left"
                                  ).pack(anchor="w", pady=(2, 0))
        self._redesenhar_relatorios = _redesenhar_relatorios

        # Ativa a tela lembrada (Executor por padrão) e desenha o nav já com
        # o item certo destacado.
        _mostrar_tela(self._tela_atual)

    # ---------- Log (drawer) ----------
    def _alternar_log(self):
        """Esconde/mostra o painel do log — a tabela de specs ganha o espaço
        todo quando ele não é necessário (item 'melhorias de UX' do
        redesign: log vira um drawer em vez de ocupar metade da tela sempre)."""
        self._log_visivel = not self._log_visivel
        if self._log_visivel:
            self._split.add(self._dir_card, weight=2)
        else:
            self._split.forget(self._dir_card)
        self.btn_toggle_log.set_text("Ocultar log" if self._log_visivel else "Mostrar log")

    # ---------- Tema (claro/escuro) ----------
    def _alternar_tema(self):
        global PALETA, STATUS_CORES, TEMA_ESCURO
        if self.rodando:
            messagebox.showwarning("Tema", "Pare a execução antes de trocar o tema.")
            return
        TEMA_ESCURO = not TEMA_ESCURO
        PALETA = PALETA_ESCURA if TEMA_ESCURO else PALETA_CLARA
        STATUS_CORES = STATUS_CORES_ESCURO if TEMA_ESCURO else STATUS_CORES_CLARO
        _salvar_tema_escuro(TEMA_ESCURO)
        self._reconstruir_ui()

    def _reconstruir_ui(self):
        """Reconstrói a UI do zero pra aplicar o novo tema — RoundedButton e
        Card guardam a cor no momento em que são criados, então só trocar o
        dict PALETA não muda o que já está desenhado na tela. Preserva log e
        resultados já obtidos, senão trocar de tema no meio de uma suíte
        apagaria tudo (ver _drenar_fila/_popular_specs)."""
        log_atual = self.log_txt.get("1.0", "end-1c")
        status_salvo = dict(self.status_por_spec)
        tempo_salvo = dict(self.tempo_por_spec)
        motivo_salvo = dict(self.motivo_por_spec)
        sugestao_salva = dict(self.sugestao_por_spec)
        resumo_salvo = self.resumo_var.get()
        filtro_salvo = "" if self._buscando_placeholder else self.filtro_var.get()
        for w in self._conteudo.winfo_children():
            w.destroy()
        self._conteudo.configure(bg=PALETA["bg"])
        self._fundo_tamanho = None  # força redesenhar o fundo (tema mudou)
        self._aplicar_tema()
        self._montar_ui()
        self._agendar_fundo()
        self._atualizar_dica()
        self._popular_specs()
        self.motivo_por_spec.update(motivo_salvo)
        self.sugestao_por_spec.update(sugestao_salva)
        for spec, status in status_salvo.items():
            self._set_status(spec, status, tempo=tempo_salvo.get(spec, "—"))
        self.resumo_var.set(resumo_salvo)
        if filtro_salvo:
            self._buscando_placeholder = False
            self.filtro_entry.configure(fg=PALETA["texto"])
            self.filtro_var.set(filtro_salvo)
        if log_atual:
            self.log_txt.insert("1.0", log_atual)
            self.log_txt.see("end")
        if projeto.dir is None:
            self.btn_play_sel.set_state("disabled")
            self.btn_play_all.set_state("disabled")

    # ---------- Cookie ----------
    def _ler_env(self):
        try:
            with open(projeto.env_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            messagebox.showerror("Erro", f"Não consegui ler cypress.env.json:\n{e}")
            return None

    def _projeto_requer_cookie(self):
        """Um projeto exige PHPSESSID quando seu cypress.env.json tem essa chave
        (caso do projeto Sebrae, que autentica por injeção de cookie)."""
        if not projeto.env_file or not os.path.exists(projeto.env_file):
            return False
        try:
            with open(projeto.env_file, "r", encoding="utf-8") as f:
                return "PHPSESSID" in json.load(f)
        except Exception:
            logger.warning("Não consegui ler %s", projeto.env_file, exc_info=True)
            return False

    def _cookie_atual(self):
        if not projeto.env_file or not os.path.exists(projeto.env_file):
            return ""
        try:
            with open(projeto.env_file, "r", encoding="utf-8") as f:
                return (json.load(f).get("PHPSESSID") or "").strip()
        except Exception:
            logger.warning("Não consegui ler %s", projeto.env_file, exc_info=True)
            return ""

    def _gravar_cookie(self, valor):
        env = self._ler_env()
        if env is None:
            return False
        env["PHPSESSID"] = valor
        try:
            with open(projeto.env_file, "w", encoding="utf-8") as f:
                json.dump(env, f, indent=2, ensure_ascii=False)
                f.write("\n")
            # Não loga nem parte do valor — é um cookie de sessão, ainda que
            # truncado não deveria ir parar em um arquivo de log em texto puro.
            self._log("[cookie] PHPSESSID atualizado.\n")
            return True
        except Exception as e:
            messagebox.showerror("Erro", f"Não consegui gravar cypress.env.json:\n{e}")
            return False

    def _pedir_cookie(self, obrigatorio=False):
        """Pede o PHPSESSID via diálogo e grava no env. Retorna True se, ao final,
        há um cookie preenchido (ou se não era obrigatório e o usuário pulou)."""
        atual = self._cookie_atual()
        titulo = "PHPSESSID (obrigatório)" if obrigatorio else "PHPSESSID"
        msg = ("Este projeto autentica por cookie de sessão.\n"
               "Faça login manual no site, copie o PHPSESSID (DevTools > Cookies)\n"
               "e cole abaixo. A sessão expira em ~30 min.")
        novo = simpledialog.askstring(titulo, msg, initialvalue=atual, parent=self.root)
        if novo is None:  # usuário cancelou
            return (not obrigatorio) and bool(atual)
        novo = novo.strip()
        if novo:
            self._gravar_cookie(novo)
            return True
        return (not obrigatorio) and bool(atual)

    # ---------- Configurar projeto (Base URL + CPF + Senha, sem VSCode) ----------
    @staticmethod
    def _localizar_cypress_config(pasta):
        """Acha o cypress.config.* dessa pasta (a extensão varia por
        projeto — .js é a mais comum, mas alguns usam .ts/.mjs/.cjs)."""
        for nome in ("cypress.config.js", "cypress.config.ts",
                     "cypress.config.mjs", "cypress.config.cjs"):
            caminho = os.path.join(pasta, nome)
            if os.path.isfile(caminho):
                return caminho
        return None

    @staticmethod
    def _ler_base_url_config_js(caminho):
        """Extrai o valor de baseUrl do cypress.config.* via regex — não é
        JSON (é JS de verdade, com defineConfig/módulos), então não dá pra
        usar json.load aqui. Retorna "" se o arquivo não existir ou não
        tiver baseUrl definido ainda."""
        try:
            with open(caminho, "r", encoding="utf-8") as f:
                texto = f.read()
        except Exception:
            return ""
        m = re.search(r"baseUrl\s*:\s*['\"]([^'\"]*)['\"]", texto)
        return m.group(1) if m else ""

    @staticmethod
    def _gravar_base_url_config_js(caminho, novo_valor):
        """Atualiza (ou insere) o baseUrl no cypress.config.* preservando o
        resto do arquivo como está — só troca o valor entre aspas se já
        existir a linha, ou insere uma logo após 'e2e: {' se ainda não
        existir (caso comum em projeto novo). Retorna False se não achou
        nem o padrão nem o bloco e2e — quem chama decide como avisar,
        nunca inventa uma estrutura que possa quebrar o arquivo."""
        try:
            with open(caminho, "r", encoding="utf-8") as f:
                texto = f.read()
        except Exception:
            logger.warning("Não consegui ler %s", caminho, exc_info=True)
            return False
        valor_escapado = novo_valor.replace("\\", "\\\\").replace("'", "\\'")
        padrao = re.compile(r"(baseUrl\s*:\s*)(['\"])([^'\"]*)(['\"])")
        if padrao.search(texto):
            texto_novo = padrao.sub(
                lambda m: f"{m.group(1)}{m.group(2)}{valor_escapado}{m.group(4)}", texto, count=1)
        else:
            m_e2e = re.search(r"e2e\s*:\s*\{", texto)
            if not m_e2e:
                return False
            pos = m_e2e.end()
            texto_novo = texto[:pos] + f"\n    baseUrl: '{valor_escapado}'," + texto[pos:]
        try:
            with open(caminho, "w", encoding="utf-8") as f:
                f.write(texto_novo)
            return True
        except Exception:
            logger.warning("Não consegui gravar %s", caminho, exc_info=True)
            return False

    def _abrir_config_projeto(self, pasta=None):
        """Botão 'Configurar projeto' — reconhece o framework da pasta (ver
        _detectar_framework) e monta o formulário certo: Cypress (Base URL +
        CPF/Senha + Jira) ou Playwright (Base URL/usuário/senha/token/TOTP do
        Salesforce + Jira) — ver CAMPOS_CONFIG_POR_FRAMEWORK. Funciona tanto
        pro projeto atualmente selecionado quanto — chamado de fora, com
        `pasta` explícito — pra um projeto recém-criado pelo Automation."""
        pasta = pasta or projeto.dir
        if not pasta or not os.path.isdir(pasta):
            messagebox.showwarning("Configurar projeto", "Selecione um projeto primeiro.")
            return
        framework = _detectar_framework(pasta) or "cypress"
        if framework == "playwright":
            caminho_config_js = None
            env_json = os.path.join(pasta, "env.json")
            if not os.path.isfile(env_json):
                messagebox.showinfo("Configurar projeto", "Não encontrei env.json nessa pasta.")
                return
        else:
            caminho_config_js = self._localizar_cypress_config(pasta)
            env_json = os.path.join(pasta, "cypress.env.json")
            if not caminho_config_js and not os.path.isfile(env_json):
                messagebox.showinfo(
                    "Configurar projeto",
                    "Não encontrei cypress.config.js nem cypress.env.json nessa pasta.")
                return
        self._janela_config_projeto(pasta, framework, caminho_config_js, env_json)

    def _janela_config_projeto(self, pasta, framework, caminho_config_js, env_json):
        """Formulário (mesmo padrão de fonte/cor do resto do app via PALETA)
        pra configurar um projeto sem abrir o VSCode — os campos vêm de
        CAMPOS_CONFIG_POR_FRAMEWORK, um por framework (Cypress: Base URL +
        CPF/Senha; Playwright: Base URL/usuário/senha/token/TOTP do
        Salesforce; ambos também trazem os campos do Jira, que antes só
        davam pra editar na mão no .json). Usa PALETA (não uma paleta fixa
        escura) — o formulário antigo aparecia escuro mesmo com o app no
        tema Claro, bug reportado pelo Celso."""
        cor_bg = PALETA["bg"]
        cor_card = PALETA["surface"]
        cor_texto = PALETA["texto"]
        cor_muted = PALETA["muted"]
        cor_borda = PALETA["borda"]

        dados_env = {}
        if os.path.isfile(env_json):
            try:
                with open(env_json, "r", encoding="utf-8") as f:
                    dados_env = json.load(f)
            except Exception:
                logger.warning("Não consegui ler %s", env_json, exc_info=True)

        campos_spec = CAMPOS_CONFIG_POR_FRAMEWORK.get(framework, CAMPOS_CONFIG_POR_FRAMEWORK["cypress"])

        janela = tk.Toplevel(self.root)
        janela.title("Configuração do Projeto")
        janela.configure(bg=cor_bg)
        janela.transient(self.root)
        janela.resizable(False, False)
        largura = int(460 * self.escala)
        # Altura acompanha a quantidade de campos (Playwright tem mais
        # campos que Cypress — Base URL/config fixo não serve mais aqui).
        altura = int(min(200 + 62 * len(campos_spec), 720) * self.escala)
        janela.geometry(f"{largura}x{altura}")
        janela.grab_set()

        margem = int(14 * self.escala)
        card = Card(janela, bg_janela=cor_bg, bg_card=cor_card, borda=cor_borda, radius=14, respiro=1)
        card.place(x=margem, y=margem, relwidth=1, relheight=1,
                  width=-2 * margem, height=-2 * margem)
        corpo_scroll = tk.Frame(card.corpo, bg=cor_card)
        corpo_scroll.pack(fill="both", expand=True, padx=20, pady=20)

        nome_ferramenta = "Playwright" if framework == "playwright" else "Cypress"
        tk.Label(corpo_scroll, text=f"Configuração do Projeto ({nome_ferramenta})",
                 bg=cor_card, fg=cor_texto,
                 font=(FONTE_NEGRITO[0], 14, FONTE_NEGRITO[1])).pack(anchor="w")
        tk.Label(corpo_scroll, text=pasta, bg=cor_card, fg=cor_muted, font=(FONTE, 9),
                 wraplength=largura - 2 * margem - 40, justify="left"
                 ).pack(anchor="w", pady=(2, 16))

        # Área com os campos rola se a lista for grande (Playwright: 8
        # campos) — sem isso, num monitor menor o rodapé (botão Salvar)
        # ficaria fora da tela em telas de resolução mais baixa.
        canvas_campos = tk.Canvas(corpo_scroll, bg=cor_card, highlightthickness=0, bd=0)
        canvas_campos.pack(side="top", fill="both", expand=True)
        corpo = tk.Frame(canvas_campos, bg=cor_card)
        canvas_campos.create_window((0, 0), window=corpo, anchor="nw")

        def _atualizar_scroll(_e=None):
            canvas_campos.configure(scrollregion=canvas_campos.bbox("all"))
        corpo.bind("<Configure>", _atualizar_scroll)

        def _campo(rotulo, valor_inicial, mascarar=False):
            tk.Label(corpo, text=rotulo, bg=cor_card, fg=cor_texto,
                     font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1])).pack(anchor="w", pady=(0, 4))
            frame = tk.Frame(corpo, bg=cor_card, highlightbackground=cor_borda,
                             highlightcolor=PALETA["azul"], highlightthickness=1, bd=0)
            frame.pack(fill="x", pady=(0, 14))
            var = tk.StringVar(value=valor_inicial)
            tk.Entry(frame, textvariable=var, bg=cor_card, fg=cor_texto,
                     insertbackground=cor_texto, relief="flat", bd=0,
                     font=(FONTE, 10), show=("*" if mascarar else "")
                     ).pack(fill="x", padx=10, pady=8)
            return var

        # vars_por_campo: chave -> (StringVar, tipo, mascarar) — tipo
        # "config_js_baseurl" é o único que NÃO vai pro dict do env (grava
        # direto no cypress.config.js via _gravar_base_url_config_js); os
        # demais são chaves literais do JSON de env (cypress.env.json ou
        # env.json).
        globais_jira = _carregar_jira_globais()
        vars_por_campo = {}
        for chave, rotulo, mascarar, tipo in campos_spec:
            if tipo == "config_js_baseurl":
                valor_inicial = self._ler_base_url_config_js(caminho_config_js) if caminho_config_js else ""
            else:
                valor_atual = str(dados_env.get(chave, ""))
                # Campos de Jira "globais" (ver CAMPOS_JIRA_GLOBAIS): se este
                # projeto ainda tem o placeholder de fábrica aqui, sugere o
                # valor lembrado de outro projeto já configurado, em vez de
                # deixar o placeholder ou vazio — evita redigitar e-mail/
                # token/chave do Jira em todo projeto novo (pedido do Celso).
                if (chave in CAMPOS_JIRA_GLOBAIS and _eh_placeholder(valor_atual)
                        and globais_jira.get(chave)):
                    valor_inicial = globais_jira[chave]
                else:
                    valor_inicial = valor_atual
            vars_por_campo[chave] = (_campo(rotulo, valor_inicial, mascarar=mascarar), tipo, mascarar)

        rodape = tk.Frame(corpo_scroll, bg=cor_card)
        rodape.pack(fill="x", pady=(10, 0), side="bottom")

        def salvar():
            erros = []
            for chave, (var, tipo, mascarar) in vars_por_campo.items():
                if tipo == "config_js_baseurl":
                    valor = var.get().strip()
                    if caminho_config_js:
                        if not self._gravar_base_url_config_js(caminho_config_js, valor):
                            erros.append("Não consegui atualizar o baseUrl em cypress.config.js "
                                          "(estrutura do arquivo não reconhecida — ajuste manualmente).")
                    elif valor:
                        erros.append("Não achei um cypress.config.js/ts/mjs/cjs nessa pasta pra "
                                      "gravar o Base URL.")
                else:
                    # Campos mascarados (senha/token/etc.) preservam exatamente
                    # o que foi digitado; os demais têm espaços nas pontas
                    # removidos (mesmo comportamento de antes pro CPF).
                    dados_env[chave] = var.get() if mascarar else var.get().strip()
            try:
                with open(env_json, "w", encoding="utf-8") as f:
                    json.dump(dados_env, f, indent=2, ensure_ascii=False)
                    f.write("\n")
            except Exception as e:
                erros.append(f"{os.path.basename(env_json)}: {e}")
                logger.warning("Não consegui gravar %s", env_json, exc_info=True)
            if erros:
                messagebox.showerror("Configurar projeto",
                                      "Falha ao salvar:\n" + "\n".join(erros))
                return
            # Propaga os campos de Jira "globais" (ver CAMPOS_JIRA_GLOBAIS)
            # pro cache global — só valores REAIS (não placeholder, não
            # vazios), pra sugerir em qualquer projeto novo configurado
            # depois. Nunca grava um placeholder no cache global.
            novos_globais = {
                chave: dados_env[chave] for chave in CAMPOS_JIRA_GLOBAIS
                if dados_env.get(chave) and not _eh_placeholder(dados_env[chave])
            }
            if novos_globais:
                atualizados = _carregar_jira_globais()
                atualizados.update(novos_globais)
                _salvar_jira_globais(atualizados)
            # Não loga valores (credenciais) — só confirma que salvou.
            self._log(f"[config] Configuração ({nome_ferramenta}) atualizada em {pasta}\n", nivel="success")
            janela.destroy()

        RoundedButton(rodape, text="Salvar", command=salvar, bg=PALETA["azul"],
                     bg_hover=PALETA["azul_hover"], fg="#ffffff", border=PALETA["azul"],
                     bg_canvas=cor_card, pady=10, padx=20).pack(side="right")
        RoundedButton(rodape, text="Cancelar", command=janela.destroy, bg=cor_card,
                     bg_hover=cor_bg, fg=cor_muted, border=cor_borda,
                     bg_canvas=cor_card, pady=10, padx=20).pack(side="right", padx=(0, 8))

        janela.protocol("WM_DELETE_WINDOW", janela.destroy)
        janela.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - largura) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - altura) // 2
        janela.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def _atualizar_dica(self):
        if projeto.dir is None:
            self.dica_var.set("Nenhum projeto selecionado — clique em Procurar… "
                              "para escolher um projeto Cypress.")
            return
        if self._projeto_requer_cookie():
            self.dica_var.set("Projeto autenticado por cookie: o PHPSESSID é pedido "
                              "ao selecionar o projeto e exigido antes de executar "
                              "(sessão expira ~30 min).")
        else:
            self.dica_var.set("")

    # ---------- Specs ----------
    def _popular_specs(self):
        for i in self.tree.get_children():
            self.tree.delete(i)
        self.iid_por_spec.clear()
        self.spec_por_iid.clear()
        self.pastas_iids.clear()
        self.pastas_ordem = []       # ordem alfabética das pastas (p/ filtro)
        self.specs_da_pasta = {}     # pasta_iid -> [specs] (p/ filtro)
        self.spec_inicio.clear()
        self.tempo_por_spec.clear()
        self.motivo_por_spec.clear()
        self.sugestao_por_spec.clear()

        grupos = {}
        for spec in listar_specs():
            pasta = _pasta_do_spec(spec)
            grupos.setdefault(pasta, []).append(spec)

        for pasta in sorted(grupos):
            # Rascunhos do Automation (/jira-automate) ficam em _drafts/ até
            # serem revisados e movidos manualmente pra outra pasta — marca
            # com 🆕 (pasta e specs) pra ficar óbvio que ainda não foi revisado.
            eh_rascunho = pasta == "_drafts"
            texto_pasta = f"🆕 {pasta}/ (rascunhos do Automation — revisar e mover)" if eh_rascunho else pasta + "/"
            pai = self.tree.insert("", "end", text=texto_pasta, open=True, tags=("pasta",), values=("", ""))
            self.pastas_iids.add(pai)
            self.pastas_ordem.append(pai)
            self.specs_da_pasta[pai] = list(grupos[pasta])
            for spec in grupos[pasta]:
                nome = spec.split("/")[-1]
                nome = f"{_icone_para_spec(nome)} {nome}"
                if eh_rascunho:
                    nome = f"🆕 {nome}"
                iid = self.tree.insert(pai, "end", text=nome, values=("—", "—"), tags=("—",))
                self.iid_por_spec[spec] = iid
                self.spec_por_iid[iid] = spec
        if getattr(self, "filtro_var", None) is not None:
            self._aplicar_filtro()
        self._atualizar_dashboard()

    PLACEHOLDER_BUSCA = "Pesquisar testes..."

    def _mostrar_placeholder_busca(self):
        self._buscando_placeholder = True
        self.filtro_var.set(self.PLACEHOLDER_BUSCA)
        self.filtro_entry.configure(fg=PALETA["muted"])

    def _foco_busca_in(self, _event=None):
        self._caixa_busca.configure(bg=PALETA["azul"])
        if self._buscando_placeholder:
            self._buscando_placeholder = False
            self.filtro_var.set("")
            self.filtro_entry.configure(fg=PALETA["texto"])

    def _foco_busca_out(self, _event=None):
        self._caixa_busca.configure(bg=PALETA["borda"])
        if not self.filtro_var.get():
            self._mostrar_placeholder_busca()

    def _aplicar_filtro(self, *_args):
        """Filtra a tabela por nome do spec (case-insensitive, busca por
        substring) — usa detach/move em vez de recriar linhas, então não
        perde status/tempo já obtidos numa execução em andamento."""
        if self._buscando_placeholder:
            return
        termo = self.filtro_var.get().strip().lower()
        for pasta_iid in self.pastas_ordem:
            tem_visivel = False
            for spec in self.specs_da_pasta.get(pasta_iid, []):
                iid = self.iid_por_spec.get(spec)
                if iid is None:
                    continue
                nome = spec.split("/")[-1].lower()
                if not termo or termo in nome:
                    self.tree.move(iid, pasta_iid, "end")
                    tem_visivel = True
                else:
                    self.tree.detach(iid)
            if tem_visivel:
                self.tree.move(pasta_iid, "", "end")
            else:
                self.tree.detach(pasta_iid)

    @staticmethod
    def _formatar_tempo(segundos):
        segundos = max(0, int(segundos))
        if segundos < 60:
            return f"{segundos}s"
        m, s = divmod(segundos, 60)
        return f"{m}m {s:02d}s"

    def _set_status(self, spec, status, tempo=None):
        if tempo is not None:
            self.tempo_por_spec[spec] = tempo
        self.status_por_spec[spec] = status
        iid = self.iid_por_spec.get(spec)
        if iid:
            rotulo = STATUS_ICONE.get(status, status)
            tempo_str = self.tempo_por_spec.get(spec, "—")
            self.tree.item(iid, values=(rotulo, tempo_str), tags=(status,))
        self._atualizar_dashboard()

    def _agendar_tick(self):
        if not self._tick_ativo:
            self._tick_ativo = True
            self._tick_cronometro()

    def _tick_cronometro(self):
        agora = time.time()
        for spec, inicio in list(self.spec_inicio.items()):
            iid = self.iid_por_spec.get(spec)
            if iid:
                self.tree.set(iid, "tempo", self._formatar_tempo(agora - inicio))
        self._atualizar_dashboard()
        if self.spec_inicio:
            self.root.after(1000, self._tick_cronometro)
        else:
            self._tick_ativo = False

    def _atualizar_dashboard(self):
        """Recalcula as StatCards + a barra de progresso a partir do estado
        já rastreado (status_por_spec/tempo etc.) — chamado a cada mudança de
        status e a cada tick do cronômetro, pra ficar 'ao vivo' durante a
        execução (o resumo_var de texto só atualiza no fim do lote)."""
        if not hasattr(self, "_dash_vars"):
            return
        total = len(self.iid_por_spec)
        selecionadas = sum(1 for iid in self.tree.selection() if iid in self.spec_por_iid)
        passed = sum(1 for s in self.status_por_spec.values() if s == "Passed")
        failed = sum(1 for s in self.status_por_spec.values() if s in ("Failed", "Error"))
        skipped = sum(1 for s in self.status_por_spec.values() if s == "Skipped")
        running = sum(1 for s in self.status_por_spec.values() if s == "Running")
        executadas = passed + failed + skipped
        self._dash_vars["total"].set(str(total))
        self._dash_vars["selecionadas"].set(str(selecionadas))
        self._dash_vars["executadas"].set(str(executadas))
        self._dash_vars["passed"].set(str(passed))
        self._dash_vars["failed"].set(str(failed))
        self._dash_vars["running"].set(str(running))
        if self.rodando and self._inicio_geral:
            tempo = self._formatar_tempo(time.time() - self._inicio_geral)
        else:
            tempo = getattr(self, "_ultimo_tempo_total", "—")
        self._dash_vars["tempo"].set(tempo)
        total_lote = getattr(self, "_total_lote", 0)
        progresso = (executadas / total_lote * 100) if total_lote else 0
        self.progress_var.set(min(progresso, 100))

    # ---------- Print (evidência) ----------
    def _print_mais_recente(self, spec):
        # Cypress salva os screenshots numa pasta com o NOME do arquivo do
        # spec (ex.: "busca-com-filtro.cy.js"), em qualquer nível dentro de
        # cypress/screenshots. Playwright (outputDir: "./screenshots", ver
        # playwright.config.js) cria 1 pasta por teste, cujo nome começa com
        # o nome do arquivo do spec sem extensão seguido do slug do título do
        # teste (ex.: "CT 9 - converter-lead-cria-...-Convertido/") — por
        # isso o glob é por PREFIXO, não pelo nome exato.
        if not projeto.dir:
            return None
        base = spec.split("/")[-1]
        if projeto.framework == "playwright":
            # splitext() só tira o ".js" final e deixaria ".spec" sobrando no
            # meio do nome (ex.: "x.spec.js" -> "x.spec") — tira a extensão
            # completa (.spec.js/.spec.ts) de uma vez, senão o prefixo nunca
            # bate com a pasta que o Playwright cria.
            nome_sem_ext = re.sub(r"\.spec\.(js|ts)$", "", base)
            padrao = os.path.join(projeto.dir, "screenshots", f"{nome_sem_ext}*", "*.png")
        else:
            padrao = os.path.join(projeto.dir, "cypress", "screenshots", "**", base, "*.png")
        pngs = glob.glob(padrao, recursive=True)
        return max(pngs, key=os.path.getmtime) if pngs else None

    def _hover_specs(self, event):
        iid = self.tree.identify_row(event.y)
        if iid == getattr(self, "_hover_atual", None):
            self._reposicionar_tooltip_motivo(event)
            return
        self._limpar_hover_specs()
        if iid and "pasta" not in self.tree.item(iid, "tags"):
            tags = tuple(t for t in self.tree.item(iid, "tags") if t != "hover")
            self.tree.item(iid, tags=tags + ("hover",))
            self._hover_atual = iid
            # Tooltip com a explicação em PT-BR da falha (item 4 do redesign)
            # — só specs com Failed/Error e motivo já capturado têm algo pra
            # mostrar; nada aparece pros demais status.
            spec = self.spec_por_iid.get(iid)
            motivo = self.motivo_por_spec.get(spec) if spec else None
            if motivo:
                self._mostrar_tooltip_motivo(event, motivo)

    def _mostrar_tooltip_motivo(self, event, texto):
        self._fechar_tooltip_motivo()
        tip = tk.Toplevel(self.root)
        tip.wm_overrideredirect(True)
        tip.attributes("-topmost", True)
        tk.Label(tip, text=texto, bg="#111827", fg="#F1F5F9",
                 font=(FONTE, 9), wraplength=320, justify="left",
                 padx=8, pady=6).pack()
        self._tooltip_motivo = tip
        self._reposicionar_tooltip_motivo(event)

    def _reposicionar_tooltip_motivo(self, event):
        tip = getattr(self, "_tooltip_motivo", None)
        if tip and tip.winfo_exists():
            tip.wm_geometry(f"+{event.x_root + 16}+{event.y_root + 12}")

    def _fechar_tooltip_motivo(self):
        tip = getattr(self, "_tooltip_motivo", None)
        if tip and tip.winfo_exists():
            tip.destroy()
        self._tooltip_motivo = None

    def _limpar_hover_specs(self):
        self._fechar_tooltip_motivo()
        prev = getattr(self, "_hover_atual", None)
        if prev and self.tree.exists(prev):
            tags = tuple(t for t in self.tree.item(prev, "tags") if t != "hover")
            self.tree.item(prev, tags=tags)
        self._hover_atual = None

    # ---------- Favoritos ----------
    def _salvar_favoritos(self):
        _gravar_config(favoritos=sorted(self.favoritos))

    def _alternar_favorito(self, spec):
        if spec in self.favoritos:
            self.favoritos.discard(spec)
        else:
            self.favoritos.add(spec)
        self._salvar_favoritos()
        if self._tela_atual == "favoritos":
            self._redesenhar_favoritos()

    def _menu_contexto_spec(self, event):
        """Clique direito num spec da árvore — favoritar/desfavoritar
        (recurso 'Favoritos' do redesign) e atalho pra rodar só aquele."""
        iid = self.tree.identify_row(event.y)
        if not iid or iid in self.pastas_iids:
            return
        self.tree.selection_set(iid)
        spec = self.spec_por_iid.get(iid)
        if not spec:
            return
        menu = tk.Menu(self.root, tearoff=0)
        eh_favorito = spec in self.favoritos
        menu.add_command(
            label=("★ Remover dos favoritos" if eh_favorito else "☆ Adicionar aos favoritos"),
            command=lambda: self._alternar_favorito(spec))
        menu.add_command(label="▶ Executar este teste",
                         command=lambda: self._iniciar([spec]))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _on_select_spec(self, _event=None):
        self._atualizar_dashboard()
        for iid in self.tree.selection():
            if iid in self.spec_por_iid:
                self._mostrar_print(self.spec_por_iid[iid])
                return

    def _esconder_linha_evidencia(self):
        self.evid_sep.pack_forget()
        self.evid_row.pack_forget()

    def _mostrar_linha_evidencia(self):
        # Separador primeiro (fica acima), depois a linha — ambos side="bottom"
        # pra não brigar com a tabela (side="top", expand=True) por espaço.
        self.evid_sep.pack(side="bottom", fill="x", padx=10)
        self.evid_row.pack(**self._evid_row_pack_opts)

    def _mostrar_print(self, spec):
        nome_spec = spec.split("/")[-1]
        caminho = self._print_mais_recente(spec)
        if not caminho:
            self._print_atual = None
            self._preview_img = None
            self._esconder_linha_evidencia()
            return
        try:
            img = tk.PhotoImage(file=caminho)
            # Thumbnail pequena (~80px de largura) — só um indicador visual,
            # o print de verdade é aberto em janela separada via "Ver print".
            fator = max(1, math.ceil(img.width() / 80))
            thumb = img.subsample(fator, fator) if fator > 1 else img
            self._preview_img = thumb  # mantém referência (evita GC)
            self.evid_thumb.config(image=thumb)
            self._print_atual = caminho
            self.preview_cap.set(f"{nome_spec}\n{os.path.basename(caminho)}")
            self.btn_abrir_print.set_state("normal")
            self._mostrar_linha_evidencia()
        except Exception as e:
            self._print_atual = None
            self._preview_img = None
            self._esconder_linha_evidencia()
            logger.warning("Não consegui gerar a thumbnail do print de %s", spec, exc_info=True)
            self._log(f"[evidência] Não consegui exibir o print de {nome_spec}: {e}\n")

    def _abrir_print_atual(self):
        if self._print_atual and os.path.exists(self._print_atual):
            try:
                os.startfile(self._print_atual)  # Windows
            except Exception as e:
                messagebox.showerror("Print", str(e))

    # ---------- Evidências (arquivo local, organizado por data) ----------
    def _pasta_evidencias(self, data=None):
        """Pasta onde as evidências ficam arquivadas: em Downloads (fora do
        repositório Cypress, onde o próprio Cypress sobrescreve
        cypress/screenshots a cada rodada), organizada por projeto e depois
        por data — Downloads/Automacao Runner - Evidencias/<projeto>/AAAA-MM-DD/."""
        if not projeto.dir:
            return None
        nome_projeto = os.path.basename(os.path.normpath(projeto.dir))
        data = data or datetime.now().strftime("%Y-%m-%d")
        pasta = os.path.join(PASTA_EVIDENCIAS_BASE, nome_projeto, data)
        try:
            os.makedirs(pasta, exist_ok=True)
        except Exception:
            logger.warning("Não consegui criar a pasta de evidências %s", pasta, exc_info=True)
            return None
        return pasta

    def _arquivar_evidencia(self, spec, status):
        """Copia o print mais recente do spec pra pasta de evidências do dia,
        com o status e o horário no nome (evita sobrescrever entre specs
        homônimos ou reexecuções do mesmo spec no mesmo dia)."""
        origem = self._print_mais_recente(spec)
        if not origem:
            return
        pasta = self._pasta_evidencias()
        if not pasta:
            return
        nome_spec = os.path.splitext(spec.split("/")[-1])[0]
        carimbo = datetime.now().strftime("%H%M%S")
        destino = os.path.join(pasta, f"{nome_spec}_{status}_{carimbo}.png")
        try:
            shutil.copy2(origem, destino)
        except Exception as e:
            logger.warning("Não consegui arquivar evidência de %s", spec, exc_info=True)
            self._log(f"[evidência] Falha ao arquivar cópia de {spec}: {e}\n")

    def _abrir_pasta_evidencias(self):
        pasta = self._pasta_evidencias()
        if not pasta:
            messagebox.showwarning("Evidências", "Selecione um projeto primeiro.")
            return
        try:
            os.startfile(pasta)  # Windows
        except Exception as e:
            messagebox.showerror("Evidências", str(e))

    # ---------- Projeto ----------
    def _trocar_projeto(self):
        """Aponta a GUI para outro projeto Cypress (item 1 do roadmap)."""
        if self.rodando:
            messagebox.showwarning("Projeto", "Pare a execução antes de trocar de projeto.")
            return
        inicial = (os.path.dirname(projeto.dir)
                   if projeto.dir and os.path.isdir(projeto.dir) else PASTA_BUSCA_PADRAO)
        escolha = filedialog.askdirectory(
            title="Selecione a pasta do projeto (Cypress ou Playwright)", initialdir=inicial)
        if not escolha:
            return
        escolha = os.path.normpath(escolha)
        if not _detectar_framework(escolha):
            messagebox.showerror(
                "Projeto inválido",
                "A pasta não parece um projeto Cypress ou Playwright.\n\n"
                "Cypress: um arquivo cypress.config.* e a pasta cypress/e2e/.\n"
                "Playwright: um arquivo playwright.config.*.")
            return
        projeto.carregar(escolha)
        _salvar_ultimo_projeto(projeto.dir)
        self.projeto_var.set(projeto.dir)
        self.btn_play_sel.set_state("normal")
        self.btn_play_all.set_state("normal")
        # Limpa status, repopula specs e atualiza a dica de contexto.
        self.status_por_spec.clear()
        self.resumo_var.set("")
        self._popular_specs()
        self._atualizar_dica()
        nome_ferramenta = "Playwright" if projeto.framework == "playwright" else "Cypress"
        self._log(f"[projeto] Agora usando ({nome_ferramenta}): {projeto.dir}\n")
        if not os.path.exists(projeto.cypress_cmd):
            self._log(f"[projeto] AVISO: {nome_ferramenta} não instalado aqui — rode 'npm install' no projeto.\n")
        # Se o projeto autentica por cookie, oferece o preenchimento já aqui
        # (após a busca da pasta). Não é obrigatório neste momento.
        if self._projeto_requer_cookie():
            self._pedir_cookie(obrigatorio=False)

    def _limpar_projeto(self):
        """Tira o projeto atual da GUI (não some do disco) — pra não sempre
        abrir já apontando pra pasta anterior, mostrando specs de um projeto
        que não é o que o usuário quer ver agora."""
        if self.rodando:
            messagebox.showwarning("Projeto", "Pare a execução antes de limpar o projeto.")
            return
        projeto.limpar()
        _salvar_ultimo_projeto(None)
        self.projeto_var.set("(nenhum projeto selecionado)")
        self.btn_play_sel.set_state("disabled")
        self.btn_play_all.set_state("disabled")
        self.status_por_spec.clear()
        self.resumo_var.set("")
        self._popular_specs()
        self._atualizar_dica()
        self._log("[projeto] Nenhum projeto selecionado.\n")

    def _pasta_projeto_completo(self, evitar, framework=None):
        """Acha uma pasta de referência que tenha o skill E o script de busca
        do Jira (projeto pronto de verdade, não só o skill copiado antes),
        evitando devolver a própria pasta nova (`evitar`). A pasta-modelo
        configurada (ver _definir_pasta_modelo) tem prioridade; senão cai pro
        jira_dir atual; senão pros padrões — Playwright ANTES de Cypress
        (pedido do Celso: Playwright passa a ser o framework padrão em tudo
        novo daqui pra frente).

        `framework`, se informado ("cypress"/"playwright"), restringe a busca
        só às candidatas desse framework — usado quando o usuário escolhe
        explicitamente qual template usar (ver _dialogo_escolher_framework)."""
        for candidata in (self.pasta_modelo_jira, self.jira_dir,
                          PASTA_JIRA_PADRAO_PLAYWRIGHT, PASTA_JIRA_PADRAO):
            if not candidata or os.path.normpath(candidata) == os.path.normpath(evitar):
                continue
            if not (os.path.isfile(os.path.join(
                    candidata, ".claude", "skills", "jira-automate", "SKILL.md"))
                    and os.path.isfile(os.path.join(candidata, "scripts", "jira-fetch-tasks.js"))):
                continue
            if framework and _detectar_framework(candidata) != framework:
                continue
            return candidata
        return None

    def _pasta_projeto_pronta(self, pasta):
        """True só se `pasta` já tem tudo que o /jira-automate precisa pra
        rodar de fato (skill + script de busca + estrutura do framework
        detectado nela) — não basta ter só o SKILL.md, como o log do Celso
        mostrou. Pasta sem framework detectável (ex.: vazia) cai no default
        Cypress, mas como nada existe mesmo, o resultado é False de qualquer
        forma — só afeta a lista de "faltando" mostrada depois."""
        framework = _detectar_framework(pasta) or "cypress"
        itens = ITENS_PROJETO_JIRA_POR_FRAMEWORK.get(framework, ITENS_PROJETO_JIRA_CYPRESS)
        return all(os.path.exists(os.path.join(pasta, item)) for item in itens)

    def _copiar_projeto_jira(self, origem, destino):
        """Copia o script de busca do Jira + estrutura do framework (support,
        specs de exemplo, config) + skill de `origem` pra `destino`, sem
        levar node_modules/.git/screenshots/segredos. O framework da CÓPIA é
        decidido pelo que `origem` tem (Cypress ou Playwright) — copiar de um
        projeto Playwright gera um destino Playwright, e vice-versa. Levanta
        exceção em caso de falha (quem chama decide como reportar). Itens
        opcionais (ITENS_OPCIONAIS_COPIA_JIRA, só Cypress por enquanto) são
        copiados só se existirem na origem — diferente dos obrigatórios, a
        ausência deles não é erro. Retorna o framework copiado, pra quem
        chamou usar nas mensagens de log."""
        framework = _detectar_framework(origem) or "cypress"
        itens = ITENS_PROJETO_JIRA_POR_FRAMEWORK.get(framework, ITENS_PROJETO_JIRA_CYPRESS)
        opcionais = ITENS_OPCIONAIS_COPIA_JIRA if framework == "cypress" else ()
        ignorar = IGNORAR_COPIA_POR_FRAMEWORK.get(framework, IGNORAR_COPIA_CYPRESS)
        for item in (*itens, *opcionais):
            src = os.path.join(origem, item)
            dst = os.path.join(destino, item)
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True, ignore=ignorar)
            elif os.path.isfile(src):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
        # Já deixa o projeto novo com e-mail/token/chave do Jira preenchidos
        # (ver _aplicar_jira_globais_em_env) se já tiverem sido lembrados de
        # outro projeto — senão, todo projeto copiado nasceria sempre com os
        # placeholders de fábrica, mesmo já sabendo esses valores.
        _aplicar_jira_globais_em_env(destino)
        return framework

    def _validar_pasta_jira(self, escolha):
        """Confere se a pasta escolhida já está pronta pro /jira-automate
        (skill + script de busca + estrutura do framework). Se não, oferece:
        copiar tudo isso de um projeto de referência, usar mesmo assim
        (sem garantias), ou cancelar. Retorna True/False."""
        if self._pasta_projeto_pronta(escolha):
            return True
        # Descobre quais frameworks têm um projeto de referência disponível
        # pra copiar (checado separadamente pra cada um — ver
        # _pasta_projeto_completo(framework=...)) — usado tanto pra montar a
        # mensagem quanto, mais abaixo, pra decidir se pergunta ao usuário
        # qual framework usar (só pergunta quando há mais de uma opção real).
        origem_cypress = self._pasta_projeto_completo(escolha, framework="cypress")
        origem_playwright = self._pasta_projeto_completo(escolha, framework="playwright")
        origens_por_framework = {"cypress": origem_cypress, "playwright": origem_playwright}
        disponiveis = [fw for fw, o in origens_por_framework.items() if o]
        # Framework só pra decidir o TEXTO da mensagem abaixo (o que de fato
        # será copiado é decidido depois, se o usuário confirmar "Sim") —
        # prioriza o que a própria pasta já parece ser, senão Playwright (se
        # disponível), senão Cypress.
        framework_ref = (_detectar_framework(escolha)
                         or ("playwright" if "playwright" in disponiveis else None)
                         or ("cypress" if "cypress" in disponiveis else None)
                         or "cypress")
        itens = ITENS_PROJETO_JIRA_POR_FRAMEWORK.get(framework_ref, ITENS_PROJETO_JIRA_CYPRESS)
        nome_ferramenta_ref = "Playwright" if framework_ref == "playwright" else "Cypress"
        faltando = [item for item in itens if not os.path.exists(os.path.join(escolha, item))]
        resposta = messagebox.askyesnocancel(
            "Projeto incompleto para o Automation",
            "Essa pasta não tem tudo que o /jira-automate precisa pra "
            "funcionar de verdade (só o skill não é suficiente — ele também "
            f"usa o script de busca do Jira e a estrutura {nome_ferramenta_ref} "
            "existente como referência de estilo).\n\n"
            "Faltando:\n" + "\n".join(f"  - {f}" for f in faltando) + "\n\n"
            "Sim = copiar tudo isso de um projeto já configurado, pra esta pasta\n"
            "Não = usar mesmo assim (o Claude pode não conseguir completar)\n"
            "Cancelar = não fazer nada")
        if resposta is None:
            return False
        if resposta is False:
            return True
        if not disponiveis:
            messagebox.showerror(
                "Cópia não disponível",
                "Não achei nenhuma pasta configurada com um projeto completo "
                "(skill + script de busca) pra copiar. Rode o Automation pelo "
                "menos uma vez num projeto já pronto antes de criar um novo.")
            return False
        # Só pergunta qual framework usar quando há de fato as DUAS opções
        # disponíveis — com só uma, perguntar seria fricção sem escolha real.
        if len(disponiveis) > 1:
            framework_escolhido = self._dialogo_escolher_framework()
            if framework_escolhido is None:
                return False  # cancelou a escolha do framework
        else:
            framework_escolhido = disponiveis[0]
        origem = origens_por_framework[framework_escolhido]
        try:
            framework_copiado = self._copiar_projeto_jira(origem, escolha)
        except Exception as e:
            messagebox.showerror("Erro ao copiar o projeto", f"{e}")
            logger.warning("Falha ao copiar projeto jira-automate de %s para %s",
                            origem, escolha, exc_info=True)
            return False
        nome_ferramenta = "Playwright" if framework_copiado == "playwright" else "Cypress"
        nome_env = "env.json" if framework_copiado == "playwright" else "cypress.env.json"
        nome_ext_spec = "*.spec.js/*.spec.ts" if framework_copiado == "playwright" else "*.cy.js"
        pasta_specs = "tests/" if framework_copiado == "playwright" else "cypress/e2e/"
        self._log(f"[jira] Projeto (skill + script + estrutura {nome_ferramenta} + "
                   f"{nome_env}) copiado de {origem} para {escolha}\n")
        self._log(f"[jira] Os specs ({nome_ext_spec}) de {pasta_specs} NÃO foram "
                   "copiados — só a estrutura/suporte; o /jira-automate gera specs "
                   "novos do zero nessa pasta.\n")
        self._log(f"[jira] {nome_env} foi copiado — a pasta nova usa a MESMA "
                   "sessão/credenciais da origem, então cuidado ao compartilhar "
                   "essa pasta com mais gente.\n")
        self._log("[jira] Vou rodar 'npm install' automaticamente antes da "
                   "busca (node_modules não é copiado — pesado demais).\n")
        # Não abre mais o formulário de "Configurar projeto" automaticamente
        # aqui — o arquivo de env já foi copiado da pasta-origem (mesma
        # sessão/credenciais), então não sobra nada pra preencher na hora;
        # só atrapalhava o fluxo de escolher a pasta do Xray logo em
        # seguida (pedido do Celso). Quem quiser revisar as credenciais usa
        # o botão "Configurar projeto" manualmente, quando quiser (só se
        # aplica a projetos Cypress/cookie — ver _projeto_requer_cookie).
        return True

    def _aplicar_estado_automation(self):
        """Reflete self.automation_habilitado nos botões 'Automation' e de
        pasta — desabilitados (cinza) quando OFF, sem escondê-los, pra manter
        o layout estável e dar pra ligar de novo sem procurar o botão."""
        estado = "normal" if self.automation_habilitado else "disabled"
        self.btn_jira.set_state(estado)

    def _alternar_automation(self, novo_valor):
        """Callback do ToggleSwitch: liga/desliga a feature Automation por
        completo (não dispara nem interrompe uma busca já em andamento —
        só evita iniciar uma nova). Estado persistido no CONFIG_FILE."""
        self.automation_habilitado = novo_valor
        _salvar_automation_habilitado(novo_valor)
        self._aplicar_estado_automation()

    def _alternar_pausa_jira(self):
        """Botão único 'Parar'/'Retomar' ao lado do Automation — suspende ou
        retoma (no SO, sem matar) toda a árvore de processos da busca do
        Jira em andamento, podendo pausar/despausar a qualquer momento.
        Não sobrevive a fechar o app (a suspensão é só em memória)."""
        if not self.rodando_jira:
            return
        if not self.proc_jira or self.proc_jira.poll() is not None:
            self._log("[jira] Ainda preparando o processo (pode estar rodando "
                      "'npm install') — tente pausar de novo em alguns segundos.\n",
                      nivel="warning")
            return
        if not self.jira_pausado:
            _suspender_ou_retomar_arvore(self.proc_jira.pid, suspender=True)
            self.jira_pausado = True
            self.btn_jira_pausar.set_text("Retomar")
            self._log("[jira] Busca pausada (processo suspenso) — clique em "
                      "'Retomar' pra continuar de onde parou.\n", nivel="warning")
        else:
            _suspender_ou_retomar_arvore(self.proc_jira.pid, suspender=False)
            self.jira_pausado = False
            self.btn_jira_pausar.set_text("Parar")
            self._log("[jira] Busca retomada.\n", nivel="info")

    def _dialogo_entrada_texto(self, titulo, explicacao, valor_inicial="", icone="📝"):
        """Diálogo genérico de 1 campo de texto (mesmo Card/PALETA usados no
        resto do app) — usado por templates de teste e outras entradas
        simples. Reaproveita o padrão de _dialogo_pasta_jira sem duplicar a
        janela do Xray (que tem texto/contexto próprios)."""
        resultado = {"valor": None}
        cor_bg = PALETA["bg"]
        cor_card = PALETA["surface"]
        cor_texto = PALETA["texto"]
        cor_muted = PALETA["muted"]
        cor_borda = PALETA["borda"]

        janela = tk.Toplevel(self.root)
        janela.title(titulo)
        janela.configure(bg=cor_bg)
        janela.transient(self.root)
        janela.resizable(False, False)
        largura, altura = int(440 * self.escala), int(260 * self.escala)
        janela.geometry(f"{largura}x{altura}")
        janela.grab_set()

        margem = int(16 * self.escala)
        card = Card(janela, bg_janela=cor_bg, bg_card=cor_card, borda=cor_borda, radius=16, respiro=1)
        card.place(x=margem, y=margem, relwidth=1, relheight=1,
                  width=-2 * margem, height=-2 * margem)
        corpo = tk.Frame(card.corpo, bg=cor_card)
        corpo.pack(fill="both", expand=True, padx=24, pady=24)

        tk.Label(corpo, text=titulo, bg=cor_card, fg=cor_texto,
                 font=(FONTE_NEGRITO[0], 15, FONTE_NEGRITO[1])).pack(anchor="w")
        tk.Label(corpo, text=explicacao, bg=cor_card, fg=cor_muted, font=(FONTE, 10),
                 justify="left", wraplength=largura - 2 * margem - 48
                 ).pack(anchor="w", pady=(6, 14))

        campo_frame = tk.Frame(corpo, bg=cor_card, highlightbackground=cor_borda,
                               highlightcolor=PALETA["azul"], highlightthickness=1, bd=0)
        campo_frame.pack(fill="x")
        tk.Label(campo_frame, text=icone, bg=cor_card, fg=cor_muted,
                 font=(FONTE, 11)).pack(side="left", padx=(10, 4), pady=10)
        var_texto = tk.StringVar(value=valor_inicial)
        entry = tk.Entry(campo_frame, textvariable=var_texto, bg=cor_card, fg=cor_texto,
                         insertbackground=cor_texto, relief="flat", bd=0, font=(FONTE, 11))
        entry.pack(side="left", fill="x", expand=True, padx=(0, 10), pady=10)
        entry.icursor("end")
        entry.focus_set()

        rodape = tk.Frame(corpo, bg=cor_card)
        rodape.pack(fill="x", pady=(20, 0), side="bottom")

        def confirmar(_e=None):
            resultado["valor"] = var_texto.get()
            janela.destroy()

        def cancelar():
            resultado["valor"] = None
            janela.destroy()

        RoundedButton(rodape, text="OK", command=confirmar, bg=PALETA["azul"],
                     bg_hover=PALETA["azul_hover"], fg="#ffffff", border=PALETA["azul"],
                     bg_canvas=cor_card, pady=11, padx=22).pack(side="right")
        RoundedButton(rodape, text="Cancelar", command=cancelar, bg=cor_card,
                     bg_hover=cor_bg, fg=cor_muted, border=cor_borda,
                     bg_canvas=cor_card, pady=11, padx=22).pack(side="right", padx=(0, 10))

        janela.bind("<Return>", confirmar)
        janela.protocol("WM_DELETE_WINDOW", cancelar)
        janela.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - largura) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - altura) // 2
        janela.geometry(f"+{max(x,0)}+{max(y,0)}")
        janela.wait_window()
        return resultado["valor"]

    def _dialogo_escolher_framework(self):
        """Pergunta qual framework usar como template do projeto novo, quando
        há tanto uma referência Cypress quanto Playwright configuradas (ver
        _validar_pasta_jira) — sem isso, a escolha ficava implícita (decidida
        por uma ordem de prioridade fixa em _pasta_projeto_completo), o que
        o Celso pediu pra deixar explícito. Retorna "cypress"/"playwright",
        ou None se cancelou."""
        resultado = {"valor": None}
        cor_bg = PALETA["bg"]
        cor_card = PALETA["surface"]
        cor_texto = PALETA["texto"]
        cor_muted = PALETA["muted"]
        cor_borda = PALETA["borda"]

        janela = tk.Toplevel(self.root)
        janela.title("Framework do projeto novo")
        janela.configure(bg=cor_bg)
        janela.transient(self.root)
        janela.resizable(False, False)
        largura, altura = int(420 * self.escala), int(240 * self.escala)
        janela.geometry(f"{largura}x{altura}")
        janela.grab_set()

        margem = int(16 * self.escala)
        card = Card(janela, bg_janela=cor_bg, bg_card=cor_card, borda=cor_borda, radius=16, respiro=1)
        card.place(x=margem, y=margem, relwidth=1, relheight=1,
                  width=-2 * margem, height=-2 * margem)
        corpo = tk.Frame(card.corpo, bg=cor_card)
        corpo.pack(fill="both", expand=True, padx=24, pady=24)

        tk.Label(corpo, text="Qual framework este projeto novo vai usar?",
                 bg=cor_card, fg=cor_texto,
                 font=(FONTE_NEGRITO[0], 13, FONTE_NEGRITO[1])).pack(anchor="w")
        tk.Label(corpo, bg=cor_card, fg=cor_muted, font=(FONTE, 10), justify="left",
                 wraplength=largura - 2 * margem - 48,
                 text="A estrutura (skill, script de busca do Jira, config e "
                      "suporte) é copiada do projeto de referência já configurado "
                      "para o framework escolhido."
                 ).pack(anchor="w", pady=(6, 18))

        def escolher(valor):
            resultado["valor"] = valor
            janela.destroy()

        def cancelar():
            resultado["valor"] = None
            janela.destroy()

        botoes = tk.Frame(corpo, bg=cor_card)
        botoes.pack(fill="x", pady=(0, 4))
        RoundedButton(botoes, text="Playwright", command=lambda: escolher("playwright"),
                     bg=PALETA["roxo"], bg_hover=PALETA["roxo_hover"], fg="#ffffff",
                     border=PALETA["roxo"], bg_canvas=cor_card, pady=11, padx=18
                     ).pack(side="left", fill="x", expand=True, padx=(0, 6))
        RoundedButton(botoes, text="Cypress", command=lambda: escolher("cypress"),
                     bg=PALETA["azul"], bg_hover=PALETA["azul_hover"], fg="#ffffff",
                     border=PALETA["azul"], bg_canvas=cor_card, pady=11, padx=18
                     ).pack(side="left", fill="x", expand=True, padx=(6, 0))
        RoundedButton(corpo, text="Cancelar", command=cancelar, bg=cor_card,
                     bg_hover=cor_bg, fg=cor_muted, border=cor_borda,
                     bg_canvas=cor_card, pady=8, padx=18).pack(pady=(14, 0))

        janela.protocol("WM_DELETE_WINDOW", cancelar)
        janela.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - largura) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - altura) // 2
        janela.geometry(f"+{max(x,0)}+{max(y,0)}")
        janela.wait_window()
        return resultado["valor"]

    def _dialogo_pasta_jira(self, valor_atual):
        """Janela custom (mesmo Card usado no resto do app) pra pedir a pasta
        do Xray — substitui o simpledialog padrão do Windows, que destoava
        do resto do app. Usa PALETA (dinâmica) pra acompanhar o tema Claro/
        Escuro ativo no momento — senão a telinha aparece escura mesmo com
        o app no tema Claro (bug reportado pelo Celso)."""
        resultado = {"valor": None}
        cor_bg = PALETA["bg"]
        cor_card = PALETA["surface"]
        cor_texto = PALETA["texto"]
        cor_muted = PALETA["muted"]
        cor_borda = PALETA["borda"]

        janela = tk.Toplevel(self.root)
        janela.title("Pasta de testes no Jira (Xray)")
        janela.configure(bg=cor_bg)
        janela.transient(self.root)
        janela.resizable(False, False)
        largura, altura = int(480 * self.escala), int(360 * self.escala)
        janela.geometry(f"{largura}x{altura}")
        janela.grab_set()

        margem = int(16 * self.escala)
        card = Card(janela, bg_janela=cor_bg, bg_card=cor_card, borda=cor_borda, radius=16, respiro=1)
        card.place(x=margem, y=margem, relwidth=1, relheight=1,
                  width=-2 * margem, height=-2 * margem)
        raiz = card.corpo

        corpo = tk.Frame(raiz, bg=cor_card)
        corpo.pack(fill="both", expand=True, padx=24, pady=24)

        tk.Label(corpo, text="Pasta de testes no Jira (Xray)", bg=cor_card, fg=cor_texto,
                 font=(FONTE_NEGRITO[0], 16, FONTE_NEGRITO[1])).pack(anchor="w")
        tk.Label(corpo, bg=cor_card, fg=cor_muted, font=(FONTE, 11), justify="left",
                 wraplength=largura - 2 * margem - 48,
                 text="Informe em qual pasta do Test Repository (Xray) estão os testes "
                      "desta demanda. O ID fica no final da URL do Xray, depois de "
                      "\"selectedFolder=\".\n\n"
                      "Deixe em branco para usar o filtro padrão (label \"Automação\")."
                 ).pack(anchor="w", pady=(8, 16))

        campo_frame = tk.Frame(corpo, bg=cor_card, highlightbackground=cor_borda,
                               highlightcolor=PALETA["azul"], highlightthickness=1, bd=0)
        campo_frame.pack(fill="x")
        tk.Label(campo_frame, text="📁", bg=cor_card, fg=cor_muted,
                 font=(FONTE, 11)).pack(side="left", padx=(10, 4), pady=10)
        var_pasta = tk.StringVar(value=valor_atual)
        entry = tk.Entry(campo_frame, textvariable=var_pasta, bg=cor_card, fg=cor_texto,
                         insertbackground=cor_texto, relief="flat", bd=0, font=(FONTE, 11))
        entry.pack(side="left", fill="x", expand=True, padx=(0, 10), pady=10)
        entry.focus_set()

        rodape = tk.Frame(corpo, bg=cor_card)
        rodape.pack(fill="x", pady=(20, 0), side="bottom")

        def confirmar(_e=None):
            resultado["valor"] = var_pasta.get()
            janela.destroy()

        def cancelar():
            resultado["valor"] = None
            janela.destroy()

        RoundedButton(rodape, text="OK", command=confirmar, bg=PALETA["azul"],
                     bg_hover=PALETA["azul_hover"], fg="#ffffff", border=PALETA["azul"],
                     bg_canvas=cor_card, pady=11, padx=22).pack(side="right")
        RoundedButton(rodape, text="Cancelar", command=cancelar, bg=cor_card,
                     bg_hover=cor_bg, fg=cor_muted, border=cor_borda,
                     bg_canvas=cor_card, pady=11, padx=22).pack(side="right", padx=(0, 10))

        janela.bind("<Return>", confirmar)
        janela.protocol("WM_DELETE_WINDOW", cancelar)
        janela.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - largura) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - altura) // 2
        janela.geometry(f"+{max(x,0)}+{max(y,0)}")
        janela.wait_window()
        return resultado["valor"]

    # ---------- Busca global (Ctrl+K) ----------
    def _comandos_busca_global(self):
        """Ações fixas oferecidas na busca global — atalho pra quem já sabe
        o que quer fazer, sem precisar navegar pela sidebar (item "recursos
        inteligentes" do redesign, estilo command palette do Raycast/Linear)."""
        return [
            ("🏠  Ir para Home", lambda: self._mostrar_tela("home")),
            ("▶  Ir para Executor", lambda: self._mostrar_tela("executor")),
            ("🔍  Ir para Criar Testes", lambda: self._mostrar_tela("criador")),
            ("⭐  Ir para Favoritos", lambda: self._mostrar_tela("favoritos")),
            ("🕒  Ir para Histórico", lambda: self._mostrar_tela("historico")),
            ("📊  Ir para Relatórios", lambda: self._mostrar_tela("relatorios")),
            ("▶  Executar tudo", self.play_tudo),
            ("▶  Executar selecionados", self.play_selecionados),
            ("🏷  Executar por Tag", self._executar_por_tag),
            ("⏹  Parar execução", self.parar),
            ("🔄  Recarregar specs", self._popular_specs),
            ("🔍  Criar Automação (buscar no Jira)", self._buscar_jira),
            ("📁  Abrir pasta de evidências", self._abrir_pasta_evidencias),
            ("⚙️  Configurar projeto", lambda: self._abrir_config_projeto()),
            ("🌓  Alternar tema Claro/Escuro", self._alternar_tema),
        ]

    def _selecionar_spec_e_focar(self, spec):
        self._mostrar_tela("executor")
        iid = self.iid_por_spec.get(spec)
        if iid:
            self.tree.selection_set(iid)
            self.tree.see(iid)
            self.tree.focus(iid)

    def _abrir_busca_global(self):
        # Só uma instância por vez — Ctrl+K de novo com a busca já aberta só
        # devolve o foco pra ela, não abre outra em cima.
        janela_existente = getattr(self, "_busca_global_janela", None)
        if janela_existente is not None and janela_existente.winfo_exists():
            janela_existente.lift()
            janela_existente._entry.focus_set()
            return

        cor_bg = PALETA["bg"]
        cor_card = PALETA["surface"]
        cor_texto = PALETA["texto"]
        cor_muted = PALETA["muted"]
        cor_borda = PALETA["borda"]

        janela = tk.Toplevel(self.root)
        self._busca_global_janela = janela
        janela.title("Busca (Ctrl+K)")
        janela.configure(bg=cor_bg)
        janela.transient(self.root)
        janela.resizable(False, False)
        largura, altura = int(480 * self.escala), int(360 * self.escala)
        janela.geometry(f"{largura}x{altura}")
        janela.grab_set()

        margem = int(12 * self.escala)
        card = Card(janela, bg_janela=cor_bg, bg_card=cor_card, borda=cor_borda, radius=14, respiro=1)
        card.place(x=margem, y=margem, relwidth=1, relheight=1,
                  width=-2 * margem, height=-2 * margem)
        corpo = tk.Frame(card.corpo, bg=cor_card)
        corpo.pack(fill="both", expand=True, padx=16, pady=16)

        campo_frame = tk.Frame(corpo, bg=cor_card, highlightbackground=cor_borda,
                               highlightcolor=PALETA["azul"], highlightthickness=1, bd=0)
        campo_frame.pack(fill="x")
        tk.Label(campo_frame, text="🔍", bg=cor_card, fg=cor_muted,
                 font=(FONTE, 11)).pack(side="left", padx=(10, 4), pady=8)
        var_filtro = tk.StringVar(value="")
        entry = tk.Entry(campo_frame, textvariable=var_filtro, bg=cor_card, fg=cor_texto,
                         insertbackground=cor_texto, relief="flat", bd=0, font=(FONTE, 11))
        entry.pack(side="left", fill="x", expand=True, padx=(0, 10), pady=8)
        janela._entry = entry

        tk.Label(corpo, text="Specs e ações rápidas — digite pra filtrar, "
                             "↑/↓ navega, Enter executa, Esc fecha.",
                 bg=cor_card, fg=cor_muted, font=(FONTE, 8)).pack(anchor="w", pady=(6, 6))

        lista = tk.Listbox(corpo, bg=cor_card, fg=cor_texto, relief="flat", bd=0,
                           highlightthickness=0, selectbackground=PALETA["azul"],
                           selectforeground="#ffffff", font=(FONTE, 10), activestyle="none")
        lista.pack(fill="both", expand=True)
        resultados = []  # paralelo aos itens da Listbox: callback de cada linha

        def _todos_itens():
            itens = list(self._comandos_busca_global())
            for spec in sorted(self.iid_por_spec):
                nome = spec.split("/")[-1]
                itens.append((f"🧪  {nome}  —  executar este teste",
                              lambda s=spec: self._selecionar_spec_e_focar(s)))
            return itens

        def _filtrar(_e=None):
            texto = var_filtro.get().strip().lower()
            lista.delete(0, "end")
            resultados.clear()
            for label, cb in _todos_itens():
                if texto in label.lower():
                    lista.insert("end", label)
                    resultados.append(cb)
            if resultados:
                lista.selection_set(0)

        def _mover_selecao(delta):
            if not resultados:
                return
            atual = lista.curselection()
            idx = (atual[0] + delta) if atual else 0
            idx = max(0, min(len(resultados) - 1, idx))
            lista.selection_clear(0, "end")
            lista.selection_set(idx)
            lista.see(idx)

        def _executar_selecao(_e=None):
            sel = lista.curselection()
            if not sel:
                return
            cb = resultados[sel[0]]
            fechar()
            cb()

        def fechar():
            self._busca_global_janela = None
            janela.destroy()

        entry.bind("<KeyRelease>", lambda e: (
            _filtrar() if e.keysym not in ("Up", "Down", "Return", "Escape") else None))
        entry.bind("<Down>", lambda e: _mover_selecao(1))
        entry.bind("<Up>", lambda e: _mover_selecao(-1))
        entry.bind("<Return>", _executar_selecao)
        entry.bind("<Escape>", lambda e: fechar())
        lista.bind("<Return>", _executar_selecao)
        lista.bind("<Double-Button-1>", _executar_selecao)
        janela.protocol("WM_DELETE_WINDOW", fechar)

        _filtrar()
        entry.focus_set()
        janela.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - largura) // 2
        y = self.root.winfo_y() + int(80 * self.escala)
        janela.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def _pedir_pasta_jira_teste(self, pasta_projeto):
        """Pergunta a pasta do Test Repository do Xray a CADA busca do
        Automation (pedido do Celso: a demanda nem sempre está no mesmo
        lugar do Jira, ele quer escolher toda vez, não uma configuração fixa
        escondida em outro lugar). Cole o ID da pasta (final da URL do
        Xray, 'selectedFolder=...'); em branco = usa o filtro padrão (label
        'Automação'). Grava no arquivo de env do projeto (cypress.env.json ou
        env.json, conforme o framework detectado — ver _detectar_framework)
        JIRA_FOLDER_ID só pra pré-preencher da próxima vez — sempre pergunta
        de novo mesmo assim.
        Retorna False se o usuário cancelou (quem chama deve abortar a busca
        inteira, não seguir com o filtro padrão sem avisar — bug reportado
        pelo Celso: cancelar aqui não podia ainda assim disparar a busca)."""
        nome_env = "env.json" if _detectar_framework(pasta_projeto) == "playwright" else "cypress.env.json"
        env_path = os.path.join(pasta_projeto, nome_env)
        dados = {}
        if os.path.isfile(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    dados = json.load(f)
            except Exception:
                logger.warning("Não consegui ler %s", env_path, exc_info=True)
        atual = (dados.get("JIRA_FOLDER_ID") or "").strip()
        novo = self._dialogo_pasta_jira(atual)
        if novo is None:
            return False  # cancelou — não mexe no arquivo nem segue com a busca
        novo = novo.strip()
        if novo == atual:
            return True  # nada mudou, não precisa regravar
        dados["JIRA_FOLDER_ID"] = novo
        try:
            with open(env_path, "w", encoding="utf-8") as f:
                json.dump(dados, f, indent=2, ensure_ascii=False)
                f.write("\n")
            self._log(f"[jira] Pasta de testes (Xray) definida pra esta busca: "
                      f"{novo or '(padrão — label Automação)'}\n")
        except Exception:
            logger.warning("Não consegui gravar JIRA_FOLDER_ID em %s", env_path, exc_info=True)
            self._log(f"[jira] Não consegui salvar a pasta escolhida em {nome_env}.\n",
                      nivel="warning")
        return True

    def _buscar_jira(self):
        """Roda o Claude Code em modo não-interativo (`-p`) chamando o skill
        /jira-automate na pasta escolhida — busca chamados novos do Jira e
        gera rascunhos de teste em _drafts/ (ver _pasta_drafts_texto), sem
        precisar abrir o chat manualmente. Usa --dangerously-skip-permissions
        porque, sem UI,
        o Claude Code não teria como pedir confirmação a cada ação (rodar o
        script Node, escrever o arquivo do rascunho) — escolha do usuário.

        Pergunta a pasta a cada clique (em vez de reusar sempre a mesma) —
        Celso gera specs para projetos diferentes, não só um fixo. A própria
        escolha da pasta já serve como confirmação de que quer rodar."""
        if self.rodando_jira or not self.automation_habilitado:
            return
        claude_cmd = shutil.which("claude")
        if not claude_cmd:
            messagebox.showerror(
                "Claude Code não encontrado",
                "Não encontrei o executável 'claude' no PATH.\n"
                "Confirme se o Claude Code CLI está instalado e acessível pelo "
                "terminal, e tente de novo.")
            return
        inicial = (self.jira_dir if self.jira_dir and os.path.isdir(self.jira_dir)
                   else PASTA_BUSCA_PADRAO)
        escolha = filedialog.askdirectory(
            title="Selecione a pasta do projeto para gerar as specs (Automation)",
            initialdir=inicial)
        if not escolha:
            return
        escolha = os.path.normpath(escolha)
        if not self._validar_pasta_jira(escolha):
            return
        self.jira_dir = escolha
        _salvar_pasta_jira(escolha)
        # Preenche e-mail/token/chave do Jira já lembrados de outro projeto
        # (ver _aplicar_jira_globais_em_env) ANTES de disparar a busca — cobre
        # tanto projeto recém-copiado quanto um já existente de antes desse
        # cache existir, que ainda tinha os placeholders de fábrica parados
        # no env.json (bug reportado pelo Celso: "Criar Testes" batia no
        # aviso de placeholder mesmo com os valores já configurados 1x antes).
        preenchidos = _aplicar_jira_globais_em_env(escolha)
        if preenchidos:
            self._log(f"[jira] Preenchi automaticamente {', '.join(sorted(preenchidos))} "
                      "com os valores já lembrados de outro projeto.\n", nivel="info")
        if not self._pedir_pasta_jira_teste(escolha):
            return  # cancelou a pasta do Xray — não dispara a busca
        # Snapshot dos rascunhos ANTES de rodar — comparado com o snapshot de
        # depois (ver _drenar_fila/"jira_fim") pra saber quantos são novos
        # desta busca, e mostrar isso pro usuário (ver _rascunhos_jira).
        self._jira_rascunhos_antes = self._rascunhos_jira(self.jira_dir)
        self.rodando_jira = True
        self.btn_jira.set_state("disabled")
        self.btn_jira_pausar.set_state("normal")
        # Mensagem amigável (pedido do Celso) — deixa óbvio que tá
        # processando, sem precisar entender o log técnico abaixo.
        self.jira_aguarde_var.set("⏳ Aguarde, estamos criando os casos de teste automatizados...")
        self._log(f"\n===== Buscando chamados do Jira em {self.jira_dir} =====\n")
        threading.Thread(target=self._worker_jira, args=(claude_cmd,), daemon=True).start()
        # Aviso só informativo (não pede decisão — a escolha da pasta acima já
        # foi a confirmação) pra deixar claro que o Automation começou a
        # rodar em segundo plano, já que não há mais feedback visual imediato
        # além do botão desabilitado.
        messagebox.showinfo(
            "Automation",
            f"Busca iniciada em segundo plano.\n\nPasta: {self.jira_dir}\n\n"
            "Acompanhe o andamento pelo log nesta própria tela.")

    @staticmethod
    def _rascunhos_jira(pasta_projeto):
        """Lista os arquivos de rascunho já gerados pelo /jira-automate em
        <e2e_dir>/_drafts/ (dentro do projeto passado) — cypress/e2e/_drafts/
        num projeto Cypress, <testDir>/_drafts/ num projeto Playwright (ex.:
        tests/_drafts/). Usado tanto pro indicador de "última busca" quanto
        pra marcar specs na árvore."""
        framework = _detectar_framework(pasta_projeto) or "cypress"
        if framework == "playwright":
            testdir = _testdir_playwright(pasta_projeto)
            achados = set()
            for ext in ("*.spec.js", "*.spec.ts"):
                achados |= set(glob.glob(os.path.join(pasta_projeto, testdir, "_drafts", ext)))
            return achados
        padrao = os.path.join(pasta_projeto, "cypress", "e2e", "_drafts", "*.cy.js")
        return set(glob.glob(padrao))

    def _instalar_dependencias_se_preciso(self, env):
        """Roda 'npm install' na pasta do Automation se node_modules ainda
        não existir (ex.: projeto recém-copiado por _copiar_projeto_jira, que
        deliberadamente não copia node_modules — pesado demais). Bloqueia
        (já estamos na thread de fundo do Jira, não na UI). Retorna False se
        a instalação falhar/expirar, pra quem chamou decidir se continua."""
        if os.path.isdir(os.path.join(self.jira_dir, "node_modules")):
            return True
        npm_cmd = shutil.which("npm")
        if not npm_cmd:
            self.fila.put(("log",
                "[jira] 'npm' não encontrado no PATH — não consegui instalar "
                "as dependências automaticamente. Rode 'npm install' manualmente.\n", "warning"))
            return False
        self.fila.put(("log", f"\n===== Instalando dependências (npm install) em "
                              f"{self.jira_dir} =====\n", "info"))
        try:
            proc = subprocess.Popen(
                [npm_cmd, "install"], cwd=self.jira_dir, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
        except Exception as e:
            self.fila.put(("log", f"[jira] Erro ao iniciar o 'npm install': {e}\n", "error"))
            return False

        def matar_por_timeout(p=proc):
            if p.poll() is None:
                self.fila.put(("log",
                    f"[jira] 'npm install' > {NPM_INSTALL_TIMEOUT_S}s — encerrando.\n", "warning"))
                _matar_processo(p)
        timer = threading.Timer(NPM_INSTALL_TIMEOUT_S, matar_por_timeout)
        timer.start()
        try:
            for linha in proc.stdout:
                self.fila.put(("log", linha))
            proc.wait()
        finally:
            timer.cancel()
        if proc.returncode != 0:
            self.fila.put(("log",
                f"[jira] 'npm install' terminou com erro (código {proc.returncode}).\n", "error"))
            return False
        self.fila.put(("log", ">>> npm install concluído.\n", "success"))
        return True

    def _worker_jira(self, claude_cmd):
        env = os.environ.copy()
        env.pop("ELECTRON_RUN_AS_NODE", None)  # mesmo motivo do _worker: evita --smoke-test
        # Zera antes do npm install (que roda primeiro): evita que um clique
        # em "Parar"/"Retomar" nessa janela de tempo suspenda por engano o
        # processo de uma busca ANTERIOR já finalizada (ver _alternar_pausa_jira).
        self.proc_jira = None
        if not self._instalar_dependencias_se_preciso(env):
            self.fila.put(("log",
                "[jira] Seguindo mesmo assim — o /jira-automate pode falhar "
                "se depender de algum pacote não instalado.\n", "warning"))
        # Marca a pasta como confiável ANTES de chamar o Claude Code — senão,
        # numa pasta com caminho nunca visto antes (qualquer scaffold-copy
        # novo do Automation), ele ignora as permissões de
        # .claude/settings.json (ver conversa/erro real do Celso).
        if not _confiar_pasta_claude(self.jira_dir):
            self.fila.put(("log",
                "[jira] Não consegui marcar a pasta como confiável automaticamente "
                "— se o Claude Code ignorar as permissões, rode 'claude' manualmente "
                "nessa pasta uma vez e aceite o diálogo de confiança.\n", "warning"))
        try:
            self.proc_jira = subprocess.Popen(
                [claude_cmd, "-p", "/jira-automate", "--dangerously-skip-permissions"],
                cwd=self.jira_dir, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
        except Exception as e:
            self.fila.put(("log", f"[jira] Erro ao iniciar o Claude Code: {e}\n", "error"))
            self.fila.put(("jira_fim",))
            return

        def matar_por_timeout(p=self.proc_jira):
            if p.poll() is None:
                self.fila.put(("log",
                    f"[jira] Tempo esgotado após {JIRA_TIMEOUT_S}s — encerrando.\n", "warning"))
                _matar_processo(p)
        timer = threading.Timer(JIRA_TIMEOUT_S, matar_por_timeout)
        timer.start()
        try:
            for linha in self.proc_jira.stdout:
                self.fila.put(("log", linha))
            self.proc_jira.wait()
        finally:
            timer.cancel()

        self.fila.put(("log",
            f"\n>>> Busca do Jira concluída (código {self.proc_jira.returncode}).\n", "success"))
        self.fila.put(("jira_fim",))

    # ---------- Execução ----------
    def _specs_alvo(self, apenas_selecionados):
        if not apenas_selecionados:
            return list(self.iid_por_spec.keys())
        specs, visto = [], set()
        for iid in self.tree.selection():
            filhos = [iid] if iid in self.spec_por_iid else list(self.tree.get_children(iid))
            for ch in filhos:
                spec = self.spec_por_iid.get(ch)
                if spec and spec not in visto:
                    visto.add(spec)
                    specs.append(spec)
        return specs

    def play_selecionados(self):
        specs = self._specs_alvo(True)
        if not specs:
            messagebox.showinfo("Play", "Selecione um ou mais specs na lista (Ctrl/Shift para múltiplos).")
            return
        self._iniciar(specs)

    def play_tudo(self):
        self._iniciar(self._specs_alvo(False))

    def _atalho_executar(self):
        """Ctrl+Enter — executa os specs selecionados, ou tudo se nada
        estiver selecionado (atalho de teclado do redesign)."""
        if self.rodando:
            return
        specs = self._specs_alvo(True)
        if specs:
            self.play_selecionados()
        else:
            self.play_tudo()

    def _executar_por_tag(self):
        """Roda só os specs cujo conteúdo tem "@tag" (convenção comum em
        describe/it do Cypress/Mocha, ex.: describe('Login @smoke', ...)) —
        não depende de plugin nenhum (cypress-grep etc.), só procura o texto
        nos arquivos já listados na árvore."""
        if self.rodando:
            return
        if not projeto.dir:
            messagebox.showwarning("Executar por Tag", "Selecione um projeto primeiro.")
            return
        tag = self._dialogo_entrada_texto(
            "Executar por Tag",
            "Informe a tag (sem @) — procuro por \"@tag\" no conteúdo dos "
            "specs e rodo só os que contêm, ex.: describe('Login @smoke', ...).",
            icone="🏷")
        if not tag:
            return
        tag = tag.strip().lstrip("@")
        if not tag:
            return
        alvo = f"@{tag}".lower()
        encontrados = []
        for spec in self.iid_por_spec:
            caminho = os.path.join(projeto.dir, spec)
            if not os.path.isfile(caminho):
                continue
            try:
                with open(caminho, "r", encoding="utf-8", errors="ignore") as f:
                    conteudo = f.read().lower()
            except Exception:
                continue
            if alvo in conteudo:
                encontrados.append(spec)
        if not encontrados:
            messagebox.showinfo("Executar por Tag", f"Nenhum spec contém \"@{tag}\".")
            return
        nomes = ", ".join(s.split("/")[-1] for s in encontrados)
        self._log(f"[tag] {len(encontrados)} spec(s) com \"@{tag}\": {nomes}\n")
        self._iniciar(encontrados)

    def _iniciar(self, specs):
        if self.rodando:
            return
        if not projeto.cypress_cmd:
            messagebox.showwarning("Projeto", "Selecione um projeto primeiro (botão Procurar…).")
            return
        nome_ferramenta = "Playwright" if projeto.framework == "playwright" else "Cypress"
        if not os.path.exists(projeto.cypress_cmd):
            messagebox.showerror(nome_ferramenta,
                                  f"Não encontrei o {nome_ferramenta} em:\n{projeto.cypress_cmd}\n"
                                  f"Rode 'npm install' no projeto.")
            return
        # PHPSESSID é OBRIGATÓRIO para projetos autenticados por cookie (Sebrae).
        if self._projeto_requer_cookie() and not self._cookie_atual():
            self._pedir_cookie(obrigatorio=True)
            if not self._cookie_atual():
                messagebox.showwarning(
                    "PHPSESSID obrigatório",
                    "Este projeto exige o PHPSESSID para autenticar.\n"
                    "Execução cancelada — preencha o cookie e tente novamente.")
                return
        self.rodando = True
        self.parar_flag.clear()
        self._inicio_geral = time.time()
        self.btn_play_sel.set_state("disabled")
        self.btn_play_all.set_state("disabled")
        self.btn_parar.set_state("normal")
        self._total_lote = len(specs)
        for s in specs:
            self._set_status(s, "Waiting", tempo="—")
        self._atualizar_dashboard()
        threading.Thread(target=self._worker, args=(specs,), daemon=True).start()

    def parar(self):
        self.parar_flag.set()
        _matar_processo(self.proc)
        self.fila.put(("log", "[parar] Interrompendo…\n"))

    def _worker(self, specs):
        env = os.environ.copy()
        env.pop("ELECTRON_RUN_AS_NODE", None)  # evita o erro --smoke-test
        passou = falhou = skip = 0
        total = len(specs)

        nome_ferramenta = "Playwright" if projeto.framework == "playwright" else "Cypress"
        # Um processo POR SPEC, em sequência: paga o boot do browser (e o
        # login, se o projeto não reaproveitar sessão entre specs) de novo a
        # cada spec — mais lento que um processo único — mas em troca, se um
        # spec travar/crashar, só ele é afetado; os próximos continuam
        # normalmente (antes, todos rodavam num processo só e um travamento
        # prendia o lote inteiro, sem chance de pular pro próximo).
        self.fila.put(("log", f"\n===== Executando {total} spec(s) — um processo {nome_ferramenta} por spec =====\n", "info"))

        for i, spec in enumerate(specs, start=1):
            if self.parar_flag.is_set():
                self.fila.put(("status", spec, "—"))
                continue

            self.fila.put(("status", spec, "Running"))
            self.fila.put(("log", f"\n----- [{i}/{total}] {spec} -----\n"))
            motivo_atual = None
            cur = {"p": 0, "f": 0, "s": 0}
            interrompido = {"timeout": False}

            if projeto.framework == "playwright":
                comando = [projeto.cypress_cmd, "test", spec]
            else:
                comando = [projeto.cypress_cmd, "run", "--spec", spec, "--browser", "electron"]
            try:
                self.proc = subprocess.Popen(
                    comando,
                    cwd=projeto.dir, env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace", bufsize=1,
                )
            except Exception as e:
                self.fila.put(("log", f"[erro] {e}\n", "error"))
                self.fila.put(("status", spec, "Error"))
                falhou += 1
                continue

            def matar_por_timeout(p=self.proc):
                if p.poll() is None:
                    interrompido["timeout"] = True
                    self.fila.put(("log",
                        f"[timeout] {spec} > {SPEC_TIMEOUT_S}s — encerrando só esse "
                        f"spec; os próximos continuam.\n", "warning"))
                    _matar_processo(p)
            # O Cypress (reporter Mocha) resume o resultado como
            # "Passing: N" / "Failing: N" / "Pending: N"; o Playwright
            # (reporter "list") resume como "N passed" / "N failed" /
            # "N skipped" — padrões diferentes, mesma lógica de contagem.
            if projeto.framework == "playwright":
                padrao_passou, padrao_falhou, padrao_skip = (
                    r"(\d+)\s+passed", r"(\d+)\s+failed", r"(\d+)\s+skipped")
            else:
                padrao_passou, padrao_falhou, padrao_skip = (
                    r"Passing:\s+(\d+)", r"Failing:\s+(\d+)", r"Pending:\s+(\d+)")

            timer = threading.Timer(SPEC_TIMEOUT_S, matar_por_timeout)
            timer.start()
            try:
                for linha in self.proc.stdout:
                    self.fila.put(("log", linha))
                    if motivo_atual is None:
                        me = re.search(r"^\s*([A-Z][A-Za-z]*Error):\s*(.+)$", linha)
                        if me:
                            motivo_atual = f"{me.group(1)}: {me.group(2).strip()}"
                    mp = re.search(padrao_passou, linha)
                    if mp:
                        cur["p"] = int(mp.group(1))
                    mf = re.search(padrao_falhou, linha)
                    if mf:
                        cur["f"] = int(mf.group(1))
                    ms = re.search(padrao_skip, linha)
                    if ms:
                        cur["s"] = int(ms.group(1))
                self.proc.wait()
            finally:
                timer.cancel()

            sem_resultado = not (cur["p"] or cur["f"] or cur["s"])
            if self.parar_flag.is_set() and sem_resultado:
                self.fila.put(("status", spec, "—"))
                continue
            if interrompido["timeout"] and sem_resultado:
                self.fila.put(("status", spec, "Error"))
                falhou += 1
                continue

            if cur["f"] > 0:
                status = "Failed"; falhou += 1
            elif cur["p"] > 0:
                status = "Passed"; passou += 1
            elif cur["s"] > 0:
                status = "Skipped"; skip += 1
            else:
                status = "Error"; falhou += 1
            if status in ("Failed", "Error") and motivo_atual:
                traducao = traduzir_erro(motivo_atual)
                self.fila.put(("log",
                    f"\n>>> Motivo da falha em {spec}:\n"
                    f"    Original : {motivo_atual}\n"
                    f"    Tradução : {traducao}\n\n", "error"))
                # Guarda a explicação também fora do log (item 4 do
                # redesign: "explicação de falha em linguagem natural") pra
                # aparecer como tooltip na árvore e na lista da Home, sem
                # precisar procurar no log.
                self.fila.put(("motivo", spec, traducao))
                sugestao = sugerir_proximo_passo(traducao)
                if sugestao:
                    self.fila.put(("log", f"    💡 Sugestão: {sugestao}\n\n", "warning"))
                    self.fila.put(("sugestao", spec, sugestao))
            self.fila.put(("status", spec, status))

            # Checagem cruzada: o parse da saída é heurístico (regex sobre
            # texto do Cypress) e pode divergir de versão pra versão. O exit
            # code do processo é a fonte de verdade (0 = passou) — se não
            # bater, avisa no log em vez de confiar cegamente no parse.
            codigo = self.proc.returncode
            if codigo == 0 and status in ("Failed", "Error"):
                aviso = (f"[aviso] {spec}: Cypress retornou código 0 (sucesso) mas eu "
                         f"classifiquei como {status} — desconfie e confira o log bruto.\n")
                self.fila.put(("log", aviso, "warning"))
                logger.warning("Divergência exit_code=0 com status=%s spec=%s", status, spec)
            elif codigo not in (0, None) and status == "Passed":
                aviso = (f"[aviso] {spec}: Cypress retornou código {codigo} (indica falha) "
                         f"mas eu classifiquei como Passed — desconfie e confira o log bruto.\n")
                self.fila.put(("log", aviso, "warning"))
                logger.warning("Divergência exit_code=%s com status=Passed spec=%s", codigo, spec)

        self.fila.put(("fim", passou, falhou, skip))

    # ---------- Fila -> UI ----------
    def _drenar_fila(self):
        try:
            while True:
                msg = self.fila.get_nowait()
                try:
                    self._processar_msg_fila(msg)
                except Exception:
                    # Uma exceção aqui NÃO PODE derrubar o loop inteiro — antes,
                    # o `self.root.after(120, self._drenar_fila)` ficava fora
                    # deste try, então qualquer erro ao processar UMA mensagem
                    # (ex.: falha ao arquivar evidência) parava a tela de
                    # atualizar pra sempre, mesmo com o Cypress ainda rodando
                    # os specs seguintes nos bastidores — parecia "parou de
                    # rodar" quando na verdade só a UI tinha congelado (bug
                    # real encontrado ao investigar relato do Celso).
                    logger.exception("Falha ao processar mensagem da fila: %r", msg)
        except queue.Empty:
            pass
        self.root.after(120, self._drenar_fila)

    def _processar_msg_fila(self, msg):
        if msg[0] == "log":
            self._log(msg[1], nivel=(msg[2] if len(msg) > 2 else None))
        elif msg[0] == "motivo":
            self.motivo_por_spec[msg[1]] = msg[2]
        elif msg[0] == "sugestao":
            self.sugestao_por_spec[msg[1]] = msg[2]
        elif msg[0] == "status":
            spec, status = msg[1], msg[2]
            if status == "Running":
                self.spec_inicio[spec] = time.time()
                self.motivo_por_spec.pop(spec, None)  # rodou de novo — descarta o motivo antigo
                self.sugestao_por_spec.pop(spec, None)
                self._set_status(spec, status, tempo="0s")
                self._agendar_tick()
            elif status == "Waiting":
                self._set_status(spec, status, tempo="—")
            else:
                inicio = self.spec_inicio.pop(spec, None)
                tempo = self._formatar_tempo(time.time() - inicio) if inicio else None
                self._set_status(spec, status, tempo=tempo)
                if status in ("Passed", "Failed", "Skipped", "Error"):
                    self._mostrar_print(spec)  # exibe a evidência do resultado
                    self._arquivar_evidencia(spec, status)  # e guarda uma cópia por data
                    _registrar_execucao(spec, status)  # histórico entre sessões (estatísticas na Home)
        elif msg[0] == "fim":
            _, p, f, s = msg
            tempo_total = (self._formatar_tempo(time.time() - self._inicio_geral)
                           if self._inicio_geral else "—")
            self._ultimo_tempo_total = tempo_total
            self.resumo_var.set(f"Passed {p} · Failed {f} · Skipped {s} · Tempo total: {tempo_total}")
            self.rodando = False
            self.btn_play_sel.set_state("normal")
            self.btn_play_all.set_state("normal")
            self.btn_parar.set_state("disabled")
            self._log(f"\n>>> Fim: Passed {p} · Failed {f} · Skipped {s} · Tempo total: {tempo_total}\n",
                      nivel=("success" if f == 0 else "warning"))
            self._atualizar_dashboard()
        elif msg[0] == "jira_fim":
            self.rodando_jira = False
            self.jira_pausado = False
            self.btn_jira_pausar.set_state("disabled")
            self.btn_jira_pausar.set_text("Parar")
            self._aplicar_estado_automation()
            self.jira_aguarde_var.set("")
            depois = self._rascunhos_jira(self.jira_dir)
            novos = len(depois - self._jira_rascunhos_antes)
            agora = datetime.now().strftime("%d/%m %H:%M")
            self.jira_status_var.set(
                f"Última busca: {agora} — {novos} spec(s) nova(s), "
                f"{len(depois)} no total em _drafts/")
            # Os rascunhos caem em cypress/e2e/_drafts/ dentro da pasta
            # do Jira — só recarrega a tabela se for a mesma pasta do
            # projeto Cypress selecionado (senão a tabela é de outro
            # projeto e não teria nada nesses rascunhos mesmo).
            if (projeto.dir and self.jira_dir
                    and os.path.normpath(projeto.dir) == os.path.normpath(self.jira_dir)):
                self._popular_specs()

    def _log(self, txt, nivel=None):
        """nivel opcional ("info"/"success"/"warning"/"error") colore a
        linha (ver tags configuradas junto do log_txt); sem nivel, insere
        neutro como sempre — compatível com todas as chamadas existentes.
        Espelha tudo também no log_jira_txt (tela "Criar Testes"), pra dar
        pra acompanhar a busca sem precisar abrir o Executor."""
        if nivel:
            self.log_txt.insert("end", txt, nivel)
        else:
            self.log_txt.insert("end", txt)
        # Limita o log a ~MAX_LOG_LINHAS linhas: em suítes longas o texto
        # cresceria sem limite e pesaria a memória da widget Tkinter.
        total_linhas = int(self.log_txt.index("end-1c").split(".")[0])
        if total_linhas > MAX_LOG_LINHAS:
            excedente = total_linhas - MAX_LOG_LINHAS
            self.log_txt.delete("1.0", f"{excedente + 1}.0")
        self.log_txt.see("end")

        log_jira = getattr(self, "log_jira_txt", None)
        if log_jira is not None:
            if nivel:
                log_jira.insert("end", txt, nivel)
            else:
                log_jira.insert("end", txt)
            total_linhas_jira = int(log_jira.index("end-1c").split(".")[0])
            if total_linhas_jira > MAX_LOG_LINHAS:
                excedente_jira = total_linhas_jira - MAX_LOG_LINHAS
                log_jira.delete("1.0", f"{excedente_jira + 1}.0")
            log_jira.see("end")


def _ativar_dpi_awareness():
    """Torna o processo DPI-aware no Windows para o texto não ficar embaçado.

    Sem isso, em telas com escala 125%/150% o Windows amplia a janela por
    bitmap (fontes borradas). Tenta Per-Monitor v2 e cai para modos anteriores.
    """
    if os.name != "nt":
        return
    import ctypes
    try:  # Windows 10 1703+: Per-Monitor v2 (melhor resultado)
        ctypes.windll.user32.SetProcessDpiAwarenessContext(
            ctypes.c_void_p(-4))  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        return
    except Exception:
        pass
    try:  # Windows 8.1+: System/Per-Monitor
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:  # Vista+: System DPI aware
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _ajustar_escala(root):
    """Alinha o tk scaling ao DPI real do monitor (fontes em ponto ficam
    proporcionais e nítidas em qualquer escala do Windows)."""
    try:
        dpi = root.winfo_fpixels("1i")  # pixels por polegada reais
        if dpi and dpi > 0:
            root.tk.call("tk", "scaling", dpi / 72.0)
    except Exception:
        pass


# Handle do lock de instância única — precisa ficar vivo (não coletado pelo
# GC) enquanto o processo roda; o Windows libera o lock sozinho quando o
# handle fecha (inclusive em crash), então não precisamos de cleanup manual.
_lock_handle = None


def _adquirir_instancia_unica():
    """Impede abrir duas instâncias da GUI ao mesmo tempo — evitaria corromper
    CONFIG_FILE ou o cypress.env.json do projeto se rodarem em paralelo.
    Só se aplica no Windows (msvcrt); em outros SOs, não trava nada."""
    global _lock_handle
    if os.name != "nt":
        return True
    try:
        _lock_handle = open(LOCK_FILE, "w")
        msvcrt.locking(_lock_handle.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        if _lock_handle:
            _lock_handle.close()
            _lock_handle = None
        return False


if __name__ == "__main__":
    if not _adquirir_instancia_unica():
        _tmp = tk.Tk()
        _tmp.withdraw()
        messagebox.showwarning(
            "Automação Runner",
            "Já existe uma instância do Automação Runner aberta.\n"
            "Feche-a antes de abrir outra (evita rodar o mesmo projeto em paralelo).")
        _tmp.destroy()
        raise SystemExit(0)
    _ativar_dpi_awareness()
    root = tk.Tk()
    _ajustar_escala(root)
    RunnerApp(root)
    root.mainloop()

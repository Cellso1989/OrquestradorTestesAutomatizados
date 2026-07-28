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
    if caminho and _eh_projeto_cypress(caminho):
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


class Projeto:
    """Estado do projeto Cypress selecionado atualmente.

    Substitui as antigas globais PROJECT_DIR/ENV_FILE/E2E_DIR/CYPRESS_CMD
    reatribuídas em vários pontos do módulo — encapsular num único objeto
    facilita testar e evita que uma reatribuição parcial deixe os 4 valores
    inconsistentes entre si.
    """

    def __init__(self):
        self.dir = None
        self.env_file = None
        self.e2e_dir = None
        self.cypress_cmd = None

    def carregar(self, caminho):
        self.dir = caminho
        self.env_file = os.path.join(caminho, "cypress.env.json")
        self.e2e_dir = os.path.join(caminho, "cypress", "e2e")
        self.cypress_cmd = os.path.join(caminho, "node_modules", ".bin", "cypress.cmd")

    def limpar(self):
        self.dir = None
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
# (não só o skill): o script que busca no Jira, e a estrutura Cypress que
# ele usa como referência de estilo pra escrever os rascunhos.
ITENS_PROJETO_JIRA = (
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
# Itens OPCIONAIS na cópia (ver _copiar_projeto_jira) — não entram na checagem
# de "projeto pronto" (ITENS_PROJETO_JIRA/_pasta_projeto_pronta) porque nem
# todo projeto existente tem isso (ex.: AutomaçãoSebrae_Homolog/Youtube não
# têm "cypress/environments" — se fosse obrigatório, esses projetos reais
# passariam a ser considerados "incompletos" à toa). Só a pasta-modelo mais
# nova (ver conversa) usa esse padrão de config por ambiente (dev/qa/staging/
# prod), copiada quando existir, ignorada quando não existir.
ITENS_OPCIONAIS_COPIA_JIRA = (
    os.path.join("cypress", "environments"),
)
# Nunca copiar: dependências e artefatos gerados — pesados e/ou específicos
# da máquina/execução de origem (node_modules é reinstalado via `npm install`
# depois, ver _worker_jira) — e os próprios specs (*.cy.js) de dentro de
# cypress/e2e, pra não levar os testes do projeto de origem pro projeto novo
# (pedido explícito do Celso: só a estrutura/suporte, não os specs em si).
IGNORAR_COPIA_CYPRESS = shutil.ignore_patterns(
    "node_modules", ".git", "screenshots", "videos", "downloads", "*.log", "*.cy.js")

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

# Paleta ESCURA — visual "QA Automation Suite" (dark premium, inspirado em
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


def listar_specs():
    """Retorna caminhos relativos (com / ) de todos os *.cy.js em cypress/e2e."""
    specs = []
    if not projeto.e2e_dir or not os.path.isdir(projeto.e2e_dir):
        return specs
    for raiz, _dirs, arquivos in os.walk(projeto.e2e_dir):
        for a in sorted(arquivos):
            if a.endswith(".cy.js"):
                full = os.path.join(raiz, a)
                rel = os.path.relpath(full, projeto.dir).replace("\\", "/")
                specs.append(rel)
    return sorted(specs)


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
                 width=58, height=30):
        bg_canvas = bg_canvas if bg_canvas is not None else PALETA["bg"]
        super().__init__(parent, width=width, height=height,
                         highlightthickness=0, bd=0, bg=bg_canvas)
        self._value = bool(value)
        self._command = command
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
        cor = self.COR_ON if self._value else self.COR_OFF
        r = self._altura // 2  # raio = metade da altura -> pílula 100% arredondada nas pontas
        trilho = self._rrect(1, 1, self._largura - 1, self._altura - 1, r)
        self.itemconfig(trilho, fill=cor, outline=cor)
        raio_bola = r - 3
        cx = (self._largura - r) if self._value else r
        # Texto "ON"/"OFF" do lado oposto à bolinha (que fica do lado ativo).
        texto = "ON" if self._value else "OFF"
        x_texto = (r - 1) if self._value else (self._largura - r + 1)
        self.create_text(x_texto, self._altura // 2, text=texto, fill="#ffffff",
                         font=(FONTE_NEGRITO[0], 8, FONTE_NEGRITO[1]))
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


# Paleta LOCAL do formulário "Configurar projeto" — hex exatos pedidos pelo
# Celso (Dark Premium inspirado em Linear/Raycast/GitHub Desktop/Vercel/
# VSCode), independente do tema geral do app (PALETA/PALETA_ESCURA/CLARA) —
# só usada dentro dessa janela específica, não afeta o resto da UI.
CFG_BG = "#0F172A"
CFG_CARD = "#111827"
CFG_INPUT = "#1E293B"
CFG_BORDA = "#334155"
CFG_PRIMARIA = "#3B82F6"
CFG_PRIMARIA_ESCURA = "#2563EB"
CFG_TEXTO = "#F1F5F9"
CFG_MUTED = "#94A3B8"
CFG_ERRO = "#F87171"

# chave do JSON -> (ícone, rótulo bonito, seção). Ícones em emoji (não
# Lucide/SVG — não existe fonte Lucide instalada nesta máquina; emoji é o
# mesmo padrão já usado no resto do app, comprovado renderizando bem, ver
# STATUS_ICONE/ICONES_SPEC). Chave que não estiver aqui cai em "Outros".
CAMPO_META = {
    "baseUrl": ("🌐", "Base URL", "Projeto"),
    "cpf": ("👤", "CPF", "Credenciais"),
    "senha": ("🔒", "Senha", "Credenciais"),
    "PHPSESSID": ("🔒", "PHPSESSID (cookie)", "Credenciais"),
    "JIRA_EMAIL": ("✉️", "E-mail", "Integração Jira"),
    "JIRA_API_TOKEN": ("🔑", "API Token", "Integração Jira"),
    "JIRA_SITE": ("🌐", "Site do Jira", "Integração Jira"),
    "JIRA_PROJECT_KEY": ("🏷️", "Projeto (chave)", "Integração Jira"),
    "JIRA_FOLDER_ID": ("📁", "Pasta de Testes no Xray (opcional)", "Integração Jira"),
    "apiUrl": ("🌐", "API URL", "Projeto"),
    "env": ("🏷️", "Ambiente", "Projeto"),
}
SECOES_ORDEM = ("Projeto", "Credenciais", "Integração Jira", "Outros")


class CampoArredondado(tk.Frame):
    """Input com cantos de verdade arredondados (Canvas + tk.Entry embutido)
    e borda que anima (~180ms) pra azul no foco — "glow" de blur real não é
    nativo do Tkinter, aproximado por um traço de borda mais grosso/vivo.
    Usado no formulário premium de 'Configurar projeto'. Suporta um botão
    👁/🙈 embutido pra mostrar/ocultar senha e token."""

    def __init__(self, parent, textvariable, bg_janela, icone="", mascarar=False,
                 com_toggle=False, altura=44, radius=10, font=None):
        super().__init__(parent, bg=bg_janela)
        self._radius = radius
        self._altura = altura
        self._icone = icone
        self._com_toggle = com_toggle
        self._mascarado = mascarar
        self._cor_atual = CFG_BORDA
        self._anim_job = None
        self._rrect_id = None
        self._canvas = tk.Canvas(self, height=altura, highlightthickness=0, bd=0, bg=bg_janela)
        self._canvas.pack(fill="both", expand=True)
        self.entry = tk.Entry(self._canvas, textvariable=textvariable, bg=CFG_INPUT,
                              fg=CFG_TEXTO, insertbackground=CFG_TEXTO, relief="flat", bd=0,
                              font=font or (FONTE, 11), show=("*" if mascarar else ""))
        self.entry.bind("<FocusIn>", lambda e: self._animar(CFG_BORDA, CFG_PRIMARIA))
        self.entry.bind("<FocusOut>", lambda e: self._animar(CFG_PRIMARIA, CFG_BORDA))
        self._canvas.bind("<Configure>", lambda e: self._redesenhar())

    def _rrect(self, x1, y1, x2, y2, r):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self._canvas.create_polygon(pts, smooth=True, splinesteps=36)

    def _redesenhar(self):
        w = max(self._canvas.winfo_width(), 2 * self._radius + 1)
        h = self._altura
        self._canvas.delete("all")
        self._rrect_id = self._rrect(1, 1, w - 1, h - 1, self._radius)
        largura_borda = 2 if self._cor_atual == CFG_PRIMARIA else 1
        self._canvas.itemconfig(self._rrect_id, fill=CFG_INPUT, outline=self._cor_atual,
                                width=largura_borda)
        pad_esq = 34 if self._icone else 12
        largura_toggle = 30 if self._com_toggle else 0
        if self._icone:
            self._canvas.create_text(12, h // 2, anchor="w", text=self._icone,
                                     font=(FONTE, 11), fill=CFG_MUTED)
        self._canvas.create_window(pad_esq, h // 2, anchor="w", window=self.entry,
                                   width=max(w - pad_esq - largura_toggle - 10, 20))
        if self._com_toggle:
            glifo = "🙈" if self._mascarado else "👁"
            item = self._canvas.create_text(w - 12, h // 2, anchor="e", text=glifo, font=(FONTE, 12))
            self._canvas.tag_bind(item, "<ButtonRelease-1>", self._alternar_mascara)
            self._canvas.tag_bind(item, "<Enter>", lambda e: self._canvas.configure(cursor="hand2"))
            self._canvas.tag_bind(item, "<Leave>", lambda e: self._canvas.configure(cursor=""))

    def _alternar_mascara(self, _e=None):
        self._mascarado = not self._mascarado
        self.entry.config(show="*" if self._mascarado else "")
        self._redesenhar()

    def _animar(self, cor_ini, cor_fim, passo=0, passos=6):
        # ~180ms (6 passos de 30ms) — mesma técnica de RoundedButton._animar,
        # só que animando o outline do Canvas em vez do fill.
        if self._anim_job:
            self._canvas.after_cancel(self._anim_job)
            self._anim_job = None
        self._cor_atual = _lerp_cor(cor_ini, cor_fim, passo / passos)
        if self._rrect_id:
            largura = 2 if passo / passos > 0.5 else 1
            self._canvas.itemconfig(self._rrect_id, outline=self._cor_atual, width=largura)
        if passo < passos:
            self._anim_job = self._canvas.after(
                30, lambda: self._animar(cor_ini, cor_fim, passo + 1, passos))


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
        self.root.title("QA Automation Suite — Senior Test Runner")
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
        self.automation_habilitado = _carregar_automation_habilitado()
        self.pasta_modelo_jira = _carregar_pasta_modelo_jira()
        self._jira_rascunhos_antes = set()
        self.iid_por_spec = {}
        self.spec_por_iid = {}
        self.pastas_iids = set()
        self.status_por_spec = {}   # spec -> status_key
        self.spec_inicio = {}       # spec -> time.time() de quando começou a rodar
        self.tempo_por_spec = {}    # spec -> tempo formatado (exibido na coluna)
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
        # não verificado) + título "QA Automation Suite" + subtítulo
        # "Senior Test Runner" (pedido explícito do Celso no redesign).
        header = ttk.Frame(self._conteudo, style="Header.TFrame", padding=(16, 12))
        header.pack(fill="x")
        titulo_frame = ttk.Frame(header, style="Header.TFrame")
        titulo_frame.grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(titulo_frame, text="🧪  QA Automation Suite",
                  style="Header.TLabel",
                  font=(FONTE_NEGRITO[0], 16, FONTE_NEGRITO[1])).pack(anchor="w")
        ttk.Label(titulo_frame, text="Senior Test Runner",
                  style="HeaderHint.TLabel",
                  font=(FONTE, 10)).pack(anchor="w")
        # Botão diz o destino do clique (não o estado atual): lua+"Escuro" no
        # tema claro, sol+"Claro" no tema escuro.
        self.btn_tema = RoundedButton(header, text=("Claro" if TEMA_ESCURO else "Escuro"),
                                      icon=(ICONE_SOL if TEMA_ESCURO else ICONE_LUA),
                                      command=self._alternar_tema, bg_canvas=PALETA["header"],
                                      padx=12, pady=6)
        self.btn_tema.grid(row=0, column=2, sticky="e", padx=(0, 12))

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

        botoes = ttk.Frame(self._conteudo, padding=(10, 10))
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

        # Linha 2, grupo "Integrações" (Automation/jira-automate) — isolado à
        # direita, mesmo estilo neutro dos demais grupos (sem tingimento de
        # cor — pedido do Celso).
        grupo_integr = _grupo_botoes(linha2)
        grupo_integr.pack(side="right")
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
        # Nota: os botões só-ícone de pasta (sugestão de pasta alvo / pasta-
        # modelo) foram removidos da tela por pedido do Celso — ambos viram
        # automáticos agora: a pasta alvo é sempre perguntada em _buscar_jira
        # e persistida sozinha, e a pasta-modelo (se já tiver sido definida
        # antes) segue usada via self.pasta_modelo_jira/_pasta_projeto_completo,
        # só que sem jeito de trocar pela UI.
        # Toggle On/Off que liga/desliga a feature Automation por completo
        # (não só dispara uma busca) — estado lembrado no CONFIG_FILE, então
        # sobrevive a reabrir o app. Ver _alternar_automation.
        self.toggle_automation = ToggleSwitch(
            grupo_integr.corpo, value=self.automation_habilitado,
            command=self._alternar_automation, bg_canvas=PALETA["surface"])
        self.toggle_automation.pack(side="left", padx=(8, 0))
        self._aplicar_estado_automation()

        # Linha 3: feedback textual da última busca do Automation (quando
        # rodou, quantos rascunhos novos apareceram) — só aparece depois da
        # primeira busca da sessão (ver "jira_fim" em _drenar_fila).
        linha3 = ttk.Frame(botoes)
        linha3.pack(fill="x", pady=(4, 0))
        self.jira_status_var = tk.StringVar(value="")
        ttk.Label(linha3, textvariable=self.jira_status_var, foreground=PALETA["muted"]
                  ).pack(side="right")

        # Split horizontal: (esquerda = tabela de specs) e (direita = log)
        split = ttk.Panedwindow(self._conteudo, orient="horizontal")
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

        split.add(esq_card, weight=3)

        # Log — na lateral, ao lado da tabela de specs, também num Card.
        dir_card = Card(split, bg_janela=PALETA["bg"])
        dir_ = dir_card.corpo
        ttk.Label(dir_, text="Log", style="Card.TLabel",
                 font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1])).pack(anchor="w", padx=10, pady=(8, 4))
        self.log_txt = tk.Text(dir_, wrap="none", bg=PALETA["log_bg"], fg=PALETA["log_fg"],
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
        split.add(dir_card, weight=2)

        # Dashboard (barra de métricas) + barra de progresso — pedido no
        # redesign, fica sempre visível embaixo do split. Atualizado ao vivo
        # (ver _atualizar_dashboard), não só no fim da execução como o
        # resumo_var de texto.
        dash = GroupBox(self._conteudo, bg_janela=PALETA["bg"], radius=14, respiro=8)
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

    # ---------- Tema (claro/escuro) ----------
    def _alternar_tema(self):
        if self.rodando:
            messagebox.showwarning("Tema", "Pare a execução antes de trocar o tema.")
            return
        global PALETA, STATUS_CORES, TEMA_ESCURO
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

    # ---------- Configurar projeto (credenciais + ambientes, sem VSCode) ----------
    # Palavras-chave usadas pra decidir quais campos mascarar (show="*") no
    # formulário — cobre os nomes de chave já vistos em projetos reais
    # (PHPSESSID, senha, JIRA_API_TOKEN etc.) sem precisar de uma lista fixa
    # por projeto, já que cada projeto Cypress pode ter um cypress.env.json
    # com chaves diferentes.
    _CHAVES_SECRETAS = ("senha", "password", "token", "secret", "session", "cookie", "phpsessid")

    @staticmethod
    def _campo_e_secreto(chave):
        chave_min = chave.lower()
        return any(p in chave_min for p in RunnerApp._CHAVES_SECRETAS)

    def _arquivos_config_projeto(self, pasta):
        """Lista (rótulo, caminho) dos arquivos JSON de configuração desse
        projeto que dá pra editar pela UI: cypress.env.json (credenciais de
        login + API do Jira) e cada *.json dentro de cypress/environments/
        (baseUrl/apiUrl por ambiente — dev/qa/staging/prod, quando existir;
        ver ITENS_OPCIONAIS_COPIA_JIRA)."""
        arquivos = []
        env_json = os.path.join(pasta, "cypress.env.json")
        if os.path.isfile(env_json):
            arquivos.append(("Credenciais (cypress.env.json)", env_json))
        pasta_envs = os.path.join(pasta, "cypress", "environments")
        if os.path.isdir(pasta_envs):
            for nome in sorted(os.listdir(pasta_envs)):
                if nome.endswith(".json"):
                    arquivos.append((f"Ambiente — {nome}", os.path.join(pasta_envs, nome)))
        return arquivos

    def _abrir_config_projeto(self, pasta=None):
        """Botão 'Configurar projeto' — pra preencher credenciais e URLs de
        ambiente direto pela interface, sem precisar abrir o VSCode (pedido
        do Celso, pensando em quem só usa o Runner). Funciona tanto pro
        projeto atualmente selecionado quanto — chamado de fora, com
        `pasta` explícito — pra um projeto recém-criado pelo Automation."""
        pasta = pasta or projeto.dir
        if not pasta or not os.path.isdir(pasta):
            messagebox.showwarning("Configurar projeto", "Selecione um projeto Cypress primeiro.")
            return
        arquivos = self._arquivos_config_projeto(pasta)
        if not arquivos:
            messagebox.showinfo(
                "Configurar projeto",
                "Essa pasta não tem cypress.env.json nem cypress/environments/ "
                "pra configurar por aqui.")
            return
        self._janela_config_projeto(pasta, arquivos)

    def _janela_config_projeto(self, pasta, arquivos):
        """Formulário premium (Dark, inspirado em Linear/Raycast/GitHub
        Desktop/Vercel/VSCode — pedido explícito do Celso, com hex exatos em
        CFG_*) pra preencher cypress.env.json + cypress/environments/*.json
        sem precisar abrir o VSCode. Campos conhecidos (CAMPO_META) ganham
        ícone e nome bonito e são agrupados em Projeto/Credenciais/
        Integração Jira; chaves desconhecidas caem em "Outros" — mantém a
        funcionalidade genérica de antes (qualquer projeto, qualquer chave)."""
        janela = tk.Toplevel(self.root)
        janela.title("Configuração do Projeto")
        janela.configure(bg=CFG_BG)
        janela.transient(self.root)
        janela.geometry(f"{int(760 * self.escala)}x{int(680 * self.escala)}")
        janela.minsize(int(560 * self.escala), int(420 * self.escala))

        margem = int(20 * self.escala)
        card = Card(janela, bg_janela=CFG_BG, bg_card=CFG_CARD, borda=CFG_BORDA, radius=16, respiro=1)
        card.place(x=margem, y=margem, relwidth=1, relheight=1,
                  width=-2 * margem, height=-2 * margem)
        raiz = card.corpo

        cabecalho = tk.Frame(raiz, bg=CFG_CARD)
        cabecalho.pack(fill="x", padx=24, pady=(24, 4))
        tk.Label(cabecalho, text="Configuração do Projeto", bg=CFG_CARD, fg=CFG_TEXTO,
                 font=(FONTE_NEGRITO[0], 24, FONTE_NEGRITO[1])).pack(anchor="w")
        tk.Label(cabecalho, bg=CFG_CARD, fg=CFG_MUTED, font=(FONTE, 13),
                 text="Configure as credenciais que serão gravadas no arquivo cypress.env.json"
                 ).pack(anchor="w", pady=(4, 0))

        # Rodapé (Cancelar/Salvar) empacotado ANTES da área rolável — assim
        # ele reserva o próprio espaço embaixo e a área rolável fica só com
        # o meio que sobra (ordem de pack importa aqui).
        rodape = tk.Frame(raiz, bg=CFG_CARD)
        rodape.pack(fill="x", padx=24, pady=(0, 24), side="bottom")

        area = tk.Frame(raiz, bg=CFG_CARD)
        area.pack(fill="both", expand=True, padx=24, pady=(16, 0))
        canvas = tk.Canvas(area, bg=CFG_CARD, highlightthickness=0, bd=0)
        vs = ttk.Scrollbar(area, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vs.set)
        canvas.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y", padx=(6, 0))
        corpo = tk.Frame(canvas, bg=CFG_CARD)
        corpo_id = canvas.create_window((0, 0), window=corpo, anchor="nw")
        corpo.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(corpo_id, width=e.width))

        # dict (caminho_arquivo, chave) -> tk.StringVar; e agrupamento por
        # seção fixa (cypress.env.json) ou por arquivo (cada ambiente).
        campos = {}
        dados_por_arquivo = {}
        secoes = {nome: [] for nome in SECOES_ORDEM}
        blocos_ambiente = []
        for rotulo_arquivo, caminho in arquivos:
            try:
                with open(caminho, "r", encoding="utf-8") as f:
                    dados = json.load(f)
            except Exception as e:
                logger.warning("Não consegui ler %s", caminho, exc_info=True)
                tk.Label(corpo, bg=CFG_CARD, fg=CFG_ERRO,
                         text=f"{rotulo_arquivo}: erro ao ler ({e})").pack(anchor="w", pady=(10, 0))
                continue
            nome_arquivo = os.path.basename(caminho)
            # "baseUrl" e "JIRA_FOLDER_ID" sempre aparecem no cypress.env.json,
            # mesmo que o projeto ainda não os tenha (pedido do Celso —
            # JIRA_FOLDER_ID é a pasta do Test Repository do Xray usada como
            # filtro manual no jira-fetch-tasks.js, opcional/vazia por padrão).
            if nome_arquivo == "cypress.env.json":
                if "baseUrl" not in dados:
                    dados = {"baseUrl": "", **dados}
                if "JIRA_FOLDER_ID" not in dados:
                    dados = {**dados, "JIRA_FOLDER_ID": ""}
            dados_por_arquivo[caminho] = dados
            for chave, valor in dados.items():
                campos[(caminho, chave)] = tk.StringVar(value="" if valor is None else str(valor))
            if nome_arquivo == "cypress.env.json":
                for chave in dados:
                    icone, rotulo_bonito, secao = CAMPO_META.get(chave, ("🔧", chave, "Outros"))
                    secoes[secao].append((icone, rotulo_bonito, caminho, chave))
            else:
                itens = [(CAMPO_META.get(chave, ("🔧", chave, None))[0],
                          CAMPO_META.get(chave, ("🔧", chave, None))[1], caminho, chave)
                         for chave in dados]
                blocos_ambiente.append((f"Ambiente — {nome_arquivo}", itens))

        estado_primeiro = {"valor": True}

        def desenhar_secao(titulo, itens):
            if not itens and titulo != "Projeto":
                return
            if not estado_primeiro["valor"]:
                tk.Frame(corpo, bg=CFG_BORDA, height=1).pack(fill="x", pady=(20, 20))
            estado_primeiro["valor"] = False
            tk.Label(corpo, text=titulo, bg=CFG_CARD, fg=CFG_TEXTO,
                     font=(FONTE_NEGRITO[0], 15, FONTE_NEGRITO[1])).pack(anchor="w", pady=(0, 14))
            if titulo == "Projeto":
                linha_pasta = tk.Frame(corpo, bg=CFG_CARD)
                linha_pasta.pack(fill="x", pady=(0, 14))
                tk.Label(linha_pasta, text="📁", bg=CFG_CARD, fg=CFG_MUTED,
                         font=(FONTE, 12)).pack(side="left", padx=(0, 8))
                tk.Label(linha_pasta, text=pasta, bg=CFG_CARD, fg=CFG_MUTED,
                         font=(FONTE, 11)).pack(side="left")
            for icone, rotulo_campo, caminho, chave in itens:
                linha = tk.Frame(corpo, bg=CFG_CARD)
                linha.pack(fill="x", pady=8)
                tk.Label(linha, text=rotulo_campo, bg=CFG_CARD, fg=CFG_TEXTO,
                         font=(FONTE_NEGRITO[0], 13, FONTE_NEGRITO[1])).pack(anchor="w")
                secreto = self._campo_e_secreto(chave)
                CampoArredondado(linha, textvariable=campos[(caminho, chave)],
                                bg_janela=CFG_CARD, icone=icone, mascarar=secreto,
                                com_toggle=secreto, altura=44, radius=10,
                                font=(FONTE, 12)).pack(fill="x", pady=(6, 0))

        for titulo in SECOES_ORDEM:
            desenhar_secao(titulo, secoes[titulo])
        for titulo, itens in blocos_ambiente:
            desenhar_secao(titulo, itens)

        def salvar():
            erros = []
            for caminho, dados in dados_por_arquivo.items():
                for chave in dados:
                    dados[chave] = campos[(caminho, chave)].get()
                try:
                    with open(caminho, "w", encoding="utf-8") as f:
                        json.dump(dados, f, indent=2, ensure_ascii=False)
                        f.write("\n")
                except Exception as e:
                    erros.append(f"{caminho}: {e}")
                    logger.warning("Não consegui gravar %s", caminho, exc_info=True)
            if erros:
                messagebox.showerror("Configurar projeto",
                                      "Falha ao salvar:\n" + "\n".join(erros))
                return
            # Não loga valores (credenciais) — só confirma que salvou.
            self._log(f"[config] Credenciais/ambientes atualizados em {pasta}\n", nivel="success")
            janela.destroy()

        # Cancelar = transparente/outline cinza com hover escuro; Salvar =
        # azul sólido (#2563EB) com texto branco — exatamente como pedido.
        RoundedButton(rodape, text="Salvar", command=salvar, bg=CFG_PRIMARIA_ESCURA,
                     bg_hover="#1D4ED8", fg="#ffffff", border=CFG_PRIMARIA_ESCURA,
                     bg_canvas=CFG_CARD, pady=11, padx=22).pack(side="right")
        RoundedButton(rodape, text="Cancelar", command=janela.destroy, bg=CFG_CARD,
                     bg_hover=CFG_BG, fg=CFG_MUTED, border=CFG_BORDA,
                     bg_canvas=CFG_CARD, pady=11, padx=22).pack(side="right", padx=(0, 10))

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

        grupos = {}
        for spec in listar_specs():
            partes = spec.split("/")  # cypress/e2e/<pasta>/<arquivo> ou cypress/e2e/<arquivo>
            pasta = partes[2] if len(partes) >= 4 else "(raiz)"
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
        # O Cypress salva os screenshots numa pasta com o NOME do arquivo do
        # spec (ex.: "busca-com-filtro.cy.js"), que pode estar em qualquer
        # nível dentro de cypress/screenshots. Procuramos por esse nome.
        if not projeto.dir:
            return None
        base = spec.split("/")[-1]
        padrao = os.path.join(projeto.dir, "cypress", "screenshots", "**", base, "*.png")
        pngs = glob.glob(padrao, recursive=True)
        return max(pngs, key=os.path.getmtime) if pngs else None

    def _hover_specs(self, event):
        iid = self.tree.identify_row(event.y)
        if iid == getattr(self, "_hover_atual", None):
            return
        self._limpar_hover_specs()
        if iid and "pasta" not in self.tree.item(iid, "tags"):
            tags = tuple(t for t in self.tree.item(iid, "tags") if t != "hover")
            self.tree.item(iid, tags=tags + ("hover",))
            self._hover_atual = iid

    def _limpar_hover_specs(self):
        prev = getattr(self, "_hover_atual", None)
        if prev and self.tree.exists(prev):
            tags = tuple(t for t in self.tree.item(prev, "tags") if t != "hover")
            self.tree.item(prev, tags=tags)
        self._hover_atual = None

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
            messagebox.showwarning("Evidências", "Selecione um projeto Cypress primeiro.")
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
            title="Selecione a pasta do projeto Cypress", initialdir=inicial)
        if not escolha:
            return
        escolha = os.path.normpath(escolha)
        if not _eh_projeto_cypress(escolha):
            messagebox.showerror(
                "Projeto inválido",
                "A pasta não parece um projeto Cypress.\n\n"
                "Esperado: um arquivo cypress.config.* e a pasta cypress/e2e/.")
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
        self._log(f"[projeto] Agora usando: {projeto.dir}\n")
        if not os.path.exists(projeto.cypress_cmd):
            self._log("[projeto] AVISO: Cypress não instalado aqui — rode 'npm install' no projeto.\n")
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

    def _pasta_projeto_completo(self, evitar):
        """Acha uma pasta de referência que tenha o skill E o script de busca
        do Jira (projeto pronto de verdade, não só o skill copiado antes),
        evitando devolver a própria pasta nova (`evitar`). A pasta-modelo
        configurada (ver _definir_pasta_modelo) tem prioridade — só cai pro
        jira_dir atual/padrão se nenhuma pasta-modelo tiver sido definida."""
        for candidata in (self.pasta_modelo_jira, self.jira_dir, PASTA_JIRA_PADRAO):
            if not candidata or os.path.normpath(candidata) == os.path.normpath(evitar):
                continue
            if (os.path.isfile(os.path.join(
                    candidata, ".claude", "skills", "jira-automate", "SKILL.md"))
                    and os.path.isfile(os.path.join(candidata, "scripts", "jira-fetch-tasks.js"))):
                return candidata
        return None

    def _pasta_projeto_pronta(self, pasta):
        """True só se `pasta` já tem tudo que o /jira-automate precisa pra
        rodar de fato (skill + script de busca + estrutura Cypress) — não
        basta ter só o SKILL.md, como o log do Celso mostrou."""
        return all(os.path.exists(os.path.join(pasta, item))
                   for item in ITENS_PROJETO_JIRA)

    def _copiar_projeto_jira(self, origem, destino):
        """Copia o script de busca do Jira + estrutura Cypress (support,
        specs de exemplo, config) + skill de `origem` pra `destino`, sem
        levar node_modules/.git/screenshots/segredos. Levanta exceção em
        caso de falha (quem chama decide como reportar). Itens opcionais
        (ITENS_OPCIONAIS_COPIA_JIRA) são copiados só se existirem na
        origem — diferente dos obrigatórios, a ausência deles não é erro."""
        for item in (*ITENS_PROJETO_JIRA, *ITENS_OPCIONAIS_COPIA_JIRA):
            src = os.path.join(origem, item)
            dst = os.path.join(destino, item)
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True,
                                 ignore=IGNORAR_COPIA_CYPRESS)
            elif os.path.isfile(src):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)

    def _validar_pasta_jira(self, escolha):
        """Confere se a pasta escolhida já está pronta pro /jira-automate
        (skill + script de busca + estrutura Cypress). Se não, oferece:
        copiar tudo isso de um projeto de referência, usar mesmo assim
        (sem garantias), ou cancelar. Retorna True/False."""
        if self._pasta_projeto_pronta(escolha):
            return True
        faltando = [item for item in ITENS_PROJETO_JIRA
                    if not os.path.exists(os.path.join(escolha, item))]
        resposta = messagebox.askyesnocancel(
            "Projeto incompleto para o Automation",
            "Essa pasta não tem tudo que o /jira-automate precisa pra "
            "funcionar de verdade (só o skill não é suficiente — ele também "
            "usa o script de busca do Jira e a estrutura Cypress existente "
            "como referência de estilo).\n\n"
            "Faltando:\n" + "\n".join(f"  - {f}" for f in faltando) + "\n\n"
            "Sim = copiar tudo isso de um projeto já configurado, pra esta pasta\n"
            "Não = usar mesmo assim (o Claude pode não conseguir completar)\n"
            "Cancelar = não fazer nada")
        if resposta is None:
            return False
        if resposta is False:
            return True
        origem = self._pasta_projeto_completo(escolha)
        if not origem:
            messagebox.showerror(
                "Cópia não disponível",
                "Não achei nenhuma pasta configurada com um projeto completo "
                "(skill + script de busca) pra copiar. Rode o Automation pelo "
                "menos uma vez num projeto já pronto antes de criar um novo.")
            return False
        try:
            self._copiar_projeto_jira(origem, escolha)
        except Exception as e:
            messagebox.showerror("Erro ao copiar o projeto", f"{e}")
            logger.warning("Falha ao copiar projeto jira-automate de %s para %s",
                            origem, escolha, exc_info=True)
            return False
        self._log(f"[jira] Projeto (skill + script + estrutura Cypress + "
                   f"cypress.env.json) copiado de {origem} para {escolha}\n")
        self._log("[jira] Os specs (*.cy.js) de cypress/e2e NÃO foram copiados "
                   "— só a estrutura/suporte; o /jira-automate gera specs novos "
                   "do zero nessa pasta.\n")
        self._log("[jira] cypress.env.json foi copiado — a pasta nova usa a "
                   "MESMA sessão/credenciais da origem (Jira e cookie), então "
                   "cuidado ao compartilhar essa pasta com mais gente.\n")
        self._log("[jira] Vou rodar 'npm install' automaticamente antes da "
                   "busca (node_modules não é copiado — pesado demais).\n")
        # Abre já o formulário de credenciais/ambientes da pasta NOVA (não a
        # do projeto atualmente selecionado no Runner) — pedido do Celso:
        # preencher isso sem precisar abrir o VSCode, logo depois de criar
        # o projeto. Só abre se sobrou algo pra configurar (ver método).
        if self._arquivos_config_projeto(escolha):
            self._abrir_config_projeto(escolha)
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

    def _pedir_pasta_jira_teste(self, pasta_projeto):
        """Pergunta a pasta do Test Repository do Xray a CADA busca do
        Automation (pedido do Celso: a demanda nem sempre está no mesmo
        lugar do Jira, ele quer escolher toda vez, não uma configuração fixa
        escondida em outro lugar). Cole o ID da pasta (final da URL do
        Xray, 'selectedFolder=...'); em branco = usa o filtro padrão (label
        'Automação'). Grava em cypress.env.json (JIRA_FOLDER_ID) só pra
        pré-preencher da próxima vez — sempre pergunta de novo mesmo assim."""
        env_path = os.path.join(pasta_projeto, "cypress.env.json")
        dados = {}
        if os.path.isfile(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    dados = json.load(f)
            except Exception:
                logger.warning("Não consegui ler %s", env_path, exc_info=True)
        atual = (dados.get("JIRA_FOLDER_ID") or "").strip()
        novo = simpledialog.askstring(
            "Pasta de testes no Jira (Xray)",
            "Cole o ID da pasta do Test Repository do Xray onde estão os "
            "testes dessa demanda (final da URL do Xray, 'selectedFolder=...').\n\n"
            "Deixe em branco pra usar o filtro padrão (label \"Automação\").",
            initialvalue=atual, parent=self.root)
        if novo is None:
            return  # cancelou — mantém o que já estava, não mexe no arquivo
        novo = novo.strip()
        if novo == atual:
            return  # nada mudou, não precisa regravar
        dados["JIRA_FOLDER_ID"] = novo
        try:
            with open(env_path, "w", encoding="utf-8") as f:
                json.dump(dados, f, indent=2, ensure_ascii=False)
                f.write("\n")
            self._log(f"[jira] Pasta de testes (Xray) definida pra esta busca: "
                      f"{novo or '(padrão — label Automação)'}\n")
        except Exception:
            logger.warning("Não consegui gravar JIRA_FOLDER_ID em %s", env_path, exc_info=True)
            self._log("[jira] Não consegui salvar a pasta escolhida em cypress.env.json.\n",
                      nivel="warning")

    def _buscar_jira(self):
        """Roda o Claude Code em modo não-interativo (`-p`) chamando o skill
        /jira-automate na pasta escolhida — busca chamados novos do Jira e
        gera rascunhos de teste em cypress/e2e/_drafts/, sem precisar abrir o
        chat manualmente. Usa --dangerously-skip-permissions porque, sem UI,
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
        self._pedir_pasta_jira_teste(escolha)
        # Snapshot dos rascunhos ANTES de rodar — comparado com o snapshot de
        # depois (ver _drenar_fila/"jira_fim") pra saber quantos são novos
        # desta busca, e mostrar isso pro usuário (ver _rascunhos_jira).
        self._jira_rascunhos_antes = self._rascunhos_jira(self.jira_dir)
        self.rodando_jira = True
        self.btn_jira.set_state("disabled")
        self.btn_jira_pausar.set_state("normal")
        self._log(f"\n===== Buscando chamados do Jira em {self.jira_dir} =====\n")
        threading.Thread(target=self._worker_jira, args=(claude_cmd,), daemon=True).start()
        # Aviso só informativo (não pede decisão — a escolha da pasta acima já
        # foi a confirmação) pra deixar claro que o Automation começou a
        # rodar em segundo plano, já que não há mais feedback visual imediato
        # além do botão desabilitado.
        messagebox.showinfo(
            "Automation",
            f"Busca iniciada em segundo plano.\n\nPasta: {self.jira_dir}\n\n"
            "Acompanhe o andamento pelo log.")

    @staticmethod
    def _rascunhos_jira(pasta_projeto):
        """Lista os arquivos de rascunho já gerados pelo /jira-automate em
        cypress/e2e/_drafts/ (dentro do projeto passado). Usado tanto pro
        indicador de "última busca" quanto pra marcar specs na árvore."""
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

    def _iniciar(self, specs):
        if self.rodando:
            return
        if not projeto.cypress_cmd:
            messagebox.showwarning("Projeto", "Selecione um projeto Cypress primeiro (botão Procurar…).")
            return
        if not os.path.exists(projeto.cypress_cmd):
            messagebox.showerror("Cypress", f"Não encontrei o Cypress em:\n{projeto.cypress_cmd}\nRode 'npm install' no projeto.")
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

        # Um processo Cypress POR SPEC, em sequência: paga o boot do Electron
        # (e o login, se o projeto não reaproveitar cy.session entre specs) de
        # novo a cada spec — mais lento que um processo único — mas em troca,
        # se um spec travar/crashar, só ele é afetado; os próximos continuam
        # normalmente (antes, todos rodavam num processo só e um travamento
        # prendia o lote inteiro, sem chance de pular pro próximo).
        self.fila.put(("log", f"\n===== Executando {total} spec(s) — um processo Cypress por spec =====\n", "info"))

        for i, spec in enumerate(specs, start=1):
            if self.parar_flag.is_set():
                self.fila.put(("status", spec, "—"))
                continue

            self.fila.put(("status", spec, "Running"))
            self.fila.put(("log", f"\n----- [{i}/{total}] {spec} -----\n"))
            motivo_atual = None
            cur = {"p": 0, "f": 0, "s": 0}
            interrompido = {"timeout": False}

            try:
                self.proc = subprocess.Popen(
                    [projeto.cypress_cmd, "run", "--spec", spec, "--browser", "electron"],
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
            timer = threading.Timer(SPEC_TIMEOUT_S, matar_por_timeout)
            timer.start()
            try:
                for linha in self.proc.stdout:
                    self.fila.put(("log", linha))
                    if motivo_atual is None:
                        me = re.search(r"^\s*([A-Z][A-Za-z]*Error):\s*(.+)$", linha)
                        if me:
                            motivo_atual = f"{me.group(1)}: {me.group(2).strip()}"
                    mp = re.search(r"Passing:\s+(\d+)", linha)
                    if mp:
                        cur["p"] = int(mp.group(1))
                    mf = re.search(r"Failing:\s+(\d+)", linha)
                    if mf:
                        cur["f"] = int(mf.group(1))
                    ms = re.search(r"Pending:\s+(\d+)", linha)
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
        elif msg[0] == "status":
            spec, status = msg[1], msg[2]
            if status == "Running":
                self.spec_inicio[spec] = time.time()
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
        neutro como sempre — compatível com todas as chamadas existentes."""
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

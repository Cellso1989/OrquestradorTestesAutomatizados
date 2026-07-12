# -*- coding: utf-8 -*-
"""
Runner GUI (Tkinter) — ferramenta independente para rodar qualquer projeto
Cypress (ex.: AutomaçãoSebrae_Prod, AutomaçãoSebrae_Homolog). Não pertence a
nenhum projeto: aponte-a via "Procurar…" — ela lembra o último projeto usado.

Recursos:
  - Atualizar o PHPSESSID (grava em cypress.env.json) — a sessão expira ~30 min.
  - Listar os specs com status (Passou / Falhou / Skip / Executando).
  - Play (selecionados), Play tudo, Parar.
  - Log ao vivo da saída do Cypress.
  - Roda SPEC A SPEC (com timeout por spec) para um travamento não derrubar o resto.

Requisitos: Python 3 (tkinter, já incluso) + dependências do projeto Cypress já
instaladas (node_modules com cypress). Não instala nada.

Uso: python runner_gui.py   (ou dê duplo clique / use run_gui.bat)
"""
import json
import logging
import math
import os
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime
from logging.handlers import RotatingFileHandler
from tkinter import ttk, messagebox, filedialog, simpledialog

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


def _carregar_ultimo_projeto():
    """Lê o último projeto usado (CONFIG_FILE). Só retorna se ainda for válido —
    evita abrir apontando para uma pasta movida/apagada."""
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            caminho = json.load(f).get("ultimo_projeto")
    except FileNotFoundError:
        return None
    except Exception:
        logger.warning("Não consegui ler %s", CONFIG_FILE, exc_info=True)
        return None
    if caminho and _eh_projeto_cypress(caminho):
        return os.path.normpath(caminho)
    return None


def _salvar_ultimo_projeto(caminho):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"ultimo_projeto": caminho}, f, indent=2, ensure_ascii=False)
    except Exception:
        # Não é crítico (só perde a memória do último projeto), mas registra
        # para dar pra diagnosticar problemas de permissão/disco depois.
        logger.warning("Não consegui gravar %s", CONFIG_FILE, exc_info=True)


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


# Projeto de automação (Cypress) atual. dir None = nenhum projeto lembrado/
# válido ainda; a GUI pede pra selecionar um ao abrir (ver RunnerApp.__init__).
projeto = Projeto()
_ultimo_projeto = _carregar_ultimo_projeto()
if _ultimo_projeto:
    projeto.carregar(_ultimo_projeto)
SPEC_TIMEOUT_S = 300  # timeout por spec (evita travar a fila inteira)
MAX_LOG_LINHAS = 5000  # teto de linhas do log na UI (evita crescer sem limite)

# Paleta — FUNDO CINZA BEM CLARO + BOTÕES CINZA (letras brancas), com LOG PRETO.
PALETA = {
    "bg": "#f1f3f5",          # fundo geral (cinza bem claro)
    "surface": "#ffffff",     # superfícies (cards, tabela, campos) — branco
    "header": "#e9ecef",      # faixa do cabeçalho (cinza claro)
    "header_txt": "#212529",  # texto escuro sobre o cabeçalho claro
    "azul": "#6c757d",        # acento (hover de cabeçalho, etc.) — CINZA
    "azul_hover": "#5a6268",
    "cinza": "#6c757d",
    "cinza_hover": "#5a6268",
    "acento": "#06b6d4",      # destaque — ciano (seleção, status "Executando")
    "acento2": "#d946ef",     # destaque — violeta elétrico (detalhes pontuais)
    "texto": "#212529",       # texto escuro (corpo, sobre o cinza claro — legibilidade)
    "muted": "#6c757d",       # texto secundário
    "sel": "#dee2e6",         # seleção na tabela
    "linha_alt": "#f8f9fa",
    "log_bg": "#000000",      # LOG PRETO
    "log_fg": "#e0e0e0",
    # Botões arredondados — CINZA, letras BRANCAS
    "btn": "#6c757d",
    "btn_hover": "#5a6268",
    "btn_txt": "#ffffff",
    "btn_dis": "#ced4da",
    "btn_borda": "#5a6268",
    "stop": "#dc2626",        # Parar em VERMELHO
    "stop_hover": "#b91c1c",
    "borda": "#ced4da",
}

# status -> (cor do texto, cor de fundo da célula) — chips sobre fundo claro
STATUS_CORES = {
    "—": ("#64748b", PALETA["surface"]),
    "Na fila": ("#dee2e6", "#495057"),
    "Executando": ("#67e8f9", "#155e75"),
    "Passou": ("#5bd68a", "#1c3f2b"),
    "Falhou": ("#f28b8b", "#4a2323"),
    "Skip": ("#f3c164", "#453413"),
    "Erro": ("#f28b8b", "#4a2323"),
}

# Fontes (definidas em runtime)
FONTE = "Segoe UI"            # fonte geral
FONTE_BTN = ("Segoe UI", "bold")  # (família, peso) dos botões
FONTE_NEGRITO = ("Segoe UI", "bold")  # (família, peso) de títulos/cabeçalhos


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

# status -> rótulo exibido (com emoji)
STATUS_ICONE = {
    "—": "—",
    "Na fila": "🕒 Na fila",
    "Executando": "⏳ Executando",
    "Passou": "✅ Passou",
    "Falhou": "❌ Falhou",
    "Skip": "⏭️ Skip",
    "Erro": "⚠️ Erro",
}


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
    """Botão arredondado (pílula) desenhado em Canvas — azul forte, com hover."""

    def __init__(self, parent, text="", command=None,
                 bg=PALETA["btn"], bg_hover=PALETA["btn_hover"], fg=PALETA["btn_txt"],
                 bg_canvas=PALETA["bg"], radius=None, padx=18, pady=10,
                 border=PALETA["btn_borda"], font=None, state="normal"):
        if font is None:
            # Fonte dos botões: Inter Medium (peso no nome da família) quando
            # instalada; senão cai no melhor disponível resolvido em runtime.
            font = (FONTE_BTN[0], 10, FONTE_BTN[1])
        peso = font[2] if len(font) > 2 else "normal"
        self._font = tkfont.Font(family=font[0], size=font[1], weight=peso)
        self._text = text
        self._command = command
        self._bg, self._bg_hover, self._fg = bg, bg_hover, fg
        self._border = border
        self._state = state
        self._cw = self._font.measure(text) + 2 * padx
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
        borda = self._border if self._state != "disabled" else "#3a4f6f"
        self.itemconfig(self._shape, fill=self._fill(hover), outline=borda, width=1)
        cor_txt = self._fg if self._state != "disabled" else "#8ea0b8"
        self.create_text(self._cw // 2, self._ch // 2, text=self._text, fill=cor_txt, font=self._font)
        self.configure(cursor="hand2" if self._state == "normal" else "arrow")

    def _enter(self, _):
        if self._state == "normal":
            self.itemconfig(self._shape, fill=self._bg_hover)

    def _leave(self, _):
        if self._state == "normal":
            self.itemconfig(self._shape, fill=self._bg)

    def _release(self, e):
        if self._state == "normal" and 0 <= e.x <= self._cw and 0 <= e.y <= self._ch and self._command:
            self._command()

    def set_state(self, s):
        self._state = s
        self._desenhar()


class LogoValtech(tk.Canvas):
    """Marca 'Valtech' + estrela de 8 pontas, desenhada em Canvas.

    Fica nítida em qualquer DPI e não depende de glifo de emoji para a estrela.
    O tamanho é derivado das métricas da fonte, então acompanha o tk scaling.
    """

    def __init__(self, parent, bg, fg, size=20, family=None, star_fill=None):
        familia = family or FONTE
        self._font = tkfont.Font(family=familia, size=size, weight="normal")
        texto = "Valtech"
        pad = 2
        tw = self._font.measure(texto)
        th = self._font.metrics("linespace")
        estrela = int(th * 0.82)          # diâmetro da estrela
        gap = int(th * 0.34)              # espaço entre palavra e estrela
        w = pad + tw + gap + estrela + pad
        h = th
        super().__init__(parent, width=w, height=h, bg=bg,
                         highlightthickness=0, bd=0, takefocus=0)
        self.create_text(pad, h / 2, text=texto, anchor="w", fill=fg,
                         font=self._font)
        cx = pad + tw + gap + estrela / 2
        self._estrela(cx, h / 2, estrela / 2, star_fill or fg)

    def _estrela(self, cx, cy, R, fill):
        # asterisco de 8 pontas: 16 vértices alternando raio externo/interno
        r = R * 0.17  # raio interno pequeno -> pontas finas (estilo Valtech)
        pts = []
        for i in range(16):
            ang = math.radians(i * 22.5 - 90.0)
            rad = R if i % 2 == 0 else r
            pts.extend([cx + rad * math.cos(ang), cy + rad * math.sin(ang)])
        self.create_polygon(pts, fill=fill, outline=fill, joinstyle="miter")


class RunnerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Automação Runner — Valtech")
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
        self.iid_por_spec = {}
        self.spec_por_iid = {}
        self.pastas_iids = set()
        self.status_por_spec = {}   # spec -> (status_key, detalhe)
        self.spec_inicio = {}       # spec -> time.time() de quando começou a rodar
        self.tempo_por_spec = {}    # spec -> tempo formatado (exibido na coluna)
        self._tick_ativo = False

        global FONTE, FONTE_BTN, FONTE_NEGRITO
        FONTE = escolher_fonte(self.root)
        FONTE_BTN = fonte_botao(self.root)
        FONTE_NEGRITO = fonte_negrito(self.root)

        self._aplicar_tema()
        self._montar_ui()
        self._atualizar_dica()
        self._popular_specs()
        if projeto.dir is None:
            self.btn_play_sel.set_state("disabled")
            self.btn_play_all.set_state("disabled")
            self.root.after(200, self._trocar_projeto)
        self.root.after(120, self._drenar_fila)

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
        st.configure("TLabel", background=PALETA["bg"], foreground=PALETA["texto"])
        st.configure("Muted.TLabel", background=PALETA["bg"], foreground=PALETA["muted"])
        # Cabeçalho (faixa azul)
        st.configure("Header.TFrame", background=PALETA["header"])
        st.configure("Header.TLabel", background=PALETA["header"], foreground=PALETA["header_txt"])
        st.configure("HeaderHint.TLabel", background=PALETA["header"], foreground="#495057")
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
        # Tabela (com borda de card)
        st.configure("Treeview", background=PALETA["surface"], fieldbackground=PALETA["surface"],
                     foreground=PALETA["texto"], rowheight=int(26 * getattr(self, "escala", 1.0)),
                     borderwidth=1, relief="solid", bordercolor=PALETA["borda"])
        st.configure("Treeview.Heading", background=PALETA["header"], foreground=PALETA["header_txt"],
                     relief="flat", padding=6, font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1]))
        st.map("Treeview.Heading", background=[("active", PALETA["azul"])],
               foreground=[("active", "#ffffff")])
        st.map("Treeview", background=[("selected", PALETA["sel"])], foreground=[("selected", PALETA["texto"])])

    # ---------- UI ----------
    def _montar_ui(self):
        # Faixa de cabeçalho azul
        header = ttk.Frame(self.root, style="Header.TFrame", padding=(12, 10))
        header.pack(fill="x")
        ttk.Label(header, text="Automação Runner",
                  style="Header.TLabel", font=(FONTE_NEGRITO[0], 13, FONTE_NEGRITO[1])).grid(row=0, column=0, columnspan=2, sticky="w")
        LogoValtech(header, bg=PALETA["header"], fg=PALETA["header_txt"],
                    size=20, star_fill="#000000").grid(row=0, column=2, sticky="e")

        # Projeto de automação — aponta a GUI para qualquer projeto Cypress.
        ttk.Label(header, text="Projeto:", style="Header.TLabel").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.projeto_var = tk.StringVar(value=projeto.dir or "(nenhum projeto selecionado)")
        self.projeto_entry = ttk.Entry(header, textvariable=self.projeto_var, state="readonly")
        self.projeto_entry.grid(row=1, column=1, sticky="we", padx=6, pady=(8, 0))
        RoundedButton(header, text="Procurar…", command=self._trocar_projeto,
                      bg_canvas=PALETA["header"]).grid(row=1, column=2, pady=(8, 0))
        header.columnconfigure(1, weight=1)

        # Dica de contexto (atualizada conforme o projeto exija ou não o cookie).
        self.dica_var = tk.StringVar(value="")
        ttk.Label(header, style="HeaderHint.TLabel", textvariable=self.dica_var
                  ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))

        botoes = ttk.Frame(self.root, padding=(10, 10))
        botoes.pack(fill="x")
        self.btn_play_sel = RoundedButton(botoes, text="▶ Play (selecionados)", command=self.play_selecionados)
        self.btn_play_sel.pack(side="left")
        self.btn_play_all = RoundedButton(botoes, text="▶ Play tudo", command=self.play_tudo)
        self.btn_play_all.pack(side="left", padx=6)
        self.btn_parar = RoundedButton(botoes, text="■ Parar", command=self.parar, state="disabled",
                                       bg=PALETA["stop"], bg_hover=PALETA["stop_hover"],
                                       fg="#ffffff", border=PALETA["stop_hover"])
        self.btn_parar.pack(side="left")
        RoundedButton(botoes, text="Recarregar specs", command=self._popular_specs).pack(side="left", padx=6)
        RoundedButton(botoes, text="Limpar log", command=lambda: self.log_txt.delete("1.0", "end")).pack(side="left", padx=6)
        RoundedButton(botoes, text="Salvar log…", command=self._salvar_log).pack(side="left")
        self.resumo_var = tk.StringVar(value="")
        ttk.Label(botoes, textvariable=self.resumo_var,
                  font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1])).pack(side="right")

        # Split vertical: (topo = tabela de specs) e (base = log, largura total)
        vsplit = ttk.Panedwindow(self.root, orient="vertical")
        vsplit.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        # Tabela de specs (agrupada por pasta)
        esq = ttk.Frame(vsplit)
        cols = ("status", "detalhe", "tempo")
        self.tree = ttk.Treeview(esq, columns=cols, show="tree headings", selectmode="extended", height=14)
        self.tree.heading("#0", text="Spec")
        self.tree.heading("status", text="Status")
        self.tree.heading("detalhe", text="Passou / Falhou / Skip")
        self.tree.heading("tempo", text="Tempo")
        self.tree.column("#0", width=int(340 * self.escala), anchor="w")
        self.tree.column("status", width=int(100 * self.escala), anchor="center")
        self.tree.column("detalhe", width=int(160 * self.escala), anchor="center")
        self.tree.column("tempo", width=int(90 * self.escala), anchor="center")
        vs = ttk.Scrollbar(esq, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        for st_nome, (fg, bg) in STATUS_CORES.items():
            self.tree.tag_configure(st_nome, foreground=fg, background=bg)
        self.tree.tag_configure("pasta", font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1]),
                                 background="#e9ecef", foreground="#212529")
        vsplit.add(esq, weight=3)

        # Log — na parte de baixo do sistema, ocupando a largura toda.
        dir_ = ttk.Frame(vsplit)
        ttk.Label(dir_, text="Log", font=(FONTE_NEGRITO[0], 10, FONTE_NEGRITO[1])).pack(anchor="w", pady=(0, 4))
        self.log_txt = tk.Text(dir_, wrap="none", bg=PALETA["log_bg"], fg=PALETA["log_fg"],
                               insertbackground=PALETA["log_fg"], relief="flat", borderwidth=0,
                               highlightthickness=1, highlightbackground=PALETA["borda"],
                               highlightcolor=PALETA["borda"], font=("Consolas", 9))
        vl = ttk.Scrollbar(dir_, orient="vertical", command=self.log_txt.yview)
        self.log_txt.configure(yscrollcommand=vl.set)
        self.log_txt.pack(side="left", fill="both", expand=True)
        vl.pack(side="right", fill="y")
        vsplit.add(dir_, weight=2)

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
        self.spec_inicio.clear()
        self.tempo_por_spec.clear()

        grupos = {}
        for spec in listar_specs():
            partes = spec.split("/")  # cypress/e2e/<pasta>/<arquivo> ou cypress/e2e/<arquivo>
            pasta = partes[2] if len(partes) >= 4 else "(raiz)"
            grupos.setdefault(pasta, []).append(spec)

        total = 0
        for pasta in sorted(grupos):
            pai = self.tree.insert("", "end", text=pasta + "/", open=True, tags=("pasta",), values=("", "", ""))
            self.pastas_iids.add(pai)
            for spec in grupos[pasta]:
                nome = spec.split("/")[-1]
                iid = self.tree.insert(pai, "end", text=nome, values=("—", "", "—"), tags=("—",))
                self.iid_por_spec[spec] = iid
                self.spec_por_iid[iid] = spec
                total += 1
        self.resumo_var.set(f"{total} specs")

    @staticmethod
    def _formatar_tempo(segundos):
        segundos = max(0, int(segundos))
        if segundos < 60:
            return f"{segundos}s"
        m, s = divmod(segundos, 60)
        return f"{m}m {s:02d}s"

    def _set_status(self, spec, status, detalhe="", tempo=None):
        if tempo is not None:
            self.tempo_por_spec[spec] = tempo
        self.status_por_spec[spec] = (status, detalhe)
        iid = self.iid_por_spec.get(spec)
        if iid:
            rotulo = STATUS_ICONE.get(status, status)
            tempo_str = self.tempo_por_spec.get(spec, "—")
            self.tree.item(iid, values=(rotulo, detalhe, tempo_str), tags=(status,))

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
        if self.spec_inicio:
            self.root.after(1000, self._tick_cronometro)
        else:
            self._tick_ativo = False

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
        self.btn_play_sel.set_state("disabled")
        self.btn_play_all.set_state("disabled")
        self.btn_parar.set_state("normal")
        for s in specs:
            self._set_status(s, "Na fila", tempo="—")
        threading.Thread(target=self._worker, args=(specs,), daemon=True).start()

    def parar(self):
        self.parar_flag.set()
        _matar_processo(self.proc)
        self.fila.put(("log", "[parar] Interrompendo…\n"))

    def _worker(self, specs):
        env = os.environ.copy()
        env.pop("ELECTRON_RUN_AS_NODE", None)  # evita o erro --smoke-test
        passou = falhou = skip = 0

        # Roda TODOS os specs selecionados num ÚNICO processo Cypress: paga o
        # boot do Electron 1x e reaproveita a sessão (cy.session) entre todos —
        # o mais rápido. O status por spec vem do parse da saída em streaming
        # (Running: -> Executando; bloco (Results) + Spec Ran: -> status final).
        base_para_spec = {os.path.basename(s): s for s in specs}
        self.fila.put(("log", f"\n===== Executando {len(specs)} spec(s) num único processo =====\n"))
        try:
            self.proc = subprocess.Popen(
                [projeto.cypress_cmd, "run", "--spec", ",".join(specs), "--browser", "electron"],
                cwd=projeto.dir, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
        except Exception as e:
            self.fila.put(("log", f"[erro] {e}\n"))
            for s in specs:
                self.fila.put(("status", s, "Erro", ""))
            self.fila.put(("fim", 0, len(specs), 0))
            return

        finalizados = set()
        atual = None                 # spec em execução (pela linha 'Running:')
        motivo_atual = None          # 1º erro (Assertion/Cypress/Type...Error) do spec atual
        cur = {"p": 0, "f": 0, "s": 0}
        # Timeout geral (rede de segurança contra travamento; escala com a
        # quantidade de specs — o normal termina bem antes).
        timeout_s = max(SPEC_TIMEOUT_S, 120 * len(specs) + 120)

        def matar_por_timeout(p=self.proc):
            if p.poll() is None:
                self.fila.put(("log", f"[timeout] > {timeout_s}s — encerrando execução.\n"))
                _matar_processo(p)
        timer = threading.Timer(timeout_s, matar_por_timeout)
        timer.start()
        try:
            for linha in self.proc.stdout:
                self.fila.put(("log", linha))
                m = re.search(r"Running:\s+(.+?\.cy\.js)", linha)
                if m:
                    atual = base_para_spec.get(m.group(1).strip())
                    if atual:
                        self.fila.put(("status", atual, "Executando", ""))
                    cur = {"p": 0, "f": 0, "s": 0}
                    motivo_atual = None
                    continue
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
                mr = re.search(r"Spec Ran:\s+(.+?\.cy\.js)", linha)
                if mr:
                    spec = base_para_spec.get(mr.group(1).strip(), atual)
                    if spec:
                        det = f'{cur["p"]} / {cur["f"]} / {cur["s"]}'
                        if cur["f"] > 0:
                            status = "Falhou"; falhou += 1
                        elif cur["p"] > 0:
                            status = "Passou"; passou += 1
                        elif cur["s"] > 0:
                            status = "Skip"; skip += 1
                        else:
                            status = "Erro"; falhou += 1
                        if status in ("Falhou", "Erro") and motivo_atual:
                            traducao = traduzir_erro(motivo_atual)
                            self.fila.put(("log",
                                f"\n>>> Motivo da falha em {spec}:\n"
                                f"    Original : {motivo_atual}\n"
                                f"    Tradução : {traducao}\n\n"))
                        self.fila.put(("status", spec, status, det))
                        finalizados.add(spec)
                    atual = None
                    motivo_atual = None
            self.proc.wait()
        finally:
            timer.cancel()

        # Specs que não fecharam (crash/abort/parada manual).
        for s in specs:
            if s in finalizados:
                continue
            if self.parar_flag.is_set():
                self.fila.put(("status", s, "—", ""))
            else:
                self.fila.put(("status", s, "Erro", ""))
                falhou += 1

        # Checagem cruzada: o parse da saída é heurístico (regex sobre texto do
        # Cypress) e pode divergir de versão pra versão. O exit code do processo
        # é a fonte de verdade (0 = tudo passou) — se não bater, avisa no log em
        # vez de deixar o usuário confiar cegamente num resultado desatualizado.
        codigo = self.proc.returncode
        if codigo == 0 and falhou > 0:
            aviso = (f"[aviso] Cypress retornou código 0 (sucesso) mas o parse contou "
                     f"{falhou} falha(s) — desconfie do resultado e confira o log bruto.\n")
            self.fila.put(("log", aviso))
            logger.warning("Divergência exit_code=0 com falhou=%d specs=%s", falhou, specs)
        elif codigo not in (0, None) and falhou == 0 and not self.parar_flag.is_set():
            aviso = (f"[aviso] Cypress retornou código {codigo} (indica falha) mas o parse "
                     f"não contou nenhuma — desconfie do resultado e confira o log bruto.\n")
            self.fila.put(("log", aviso))
            logger.warning("Divergência exit_code=%s com falhou=0 specs=%s", codigo, specs)

        self.fila.put(("fim", passou, falhou, skip))

    # ---------- Fila -> UI ----------
    def _drenar_fila(self):
        try:
            while True:
                msg = self.fila.get_nowait()
                if msg[0] == "log":
                    self._log(msg[1])
                elif msg[0] == "status":
                    spec, status, detalhe = msg[1], msg[2], msg[3]
                    if status == "Executando":
                        self.spec_inicio[spec] = time.time()
                        self._set_status(spec, status, detalhe, tempo="0s")
                        self._agendar_tick()
                    elif status == "Na fila":
                        self._set_status(spec, status, detalhe, tempo="—")
                    else:
                        inicio = self.spec_inicio.pop(spec, None)
                        tempo = self._formatar_tempo(time.time() - inicio) if inicio else None
                        self._set_status(spec, status, detalhe, tempo=tempo)
                elif msg[0] == "fim":
                    _, p, f, s = msg
                    self.resumo_var.set(f"Passou {p} · Falhou {f} · Skip {s}")
                    self.rodando = False
                    self.btn_play_sel.set_state("normal")
                    self.btn_play_all.set_state("normal")
                    self.btn_parar.set_state("disabled")
                    self._log(f"\n>>> Fim: Passou {p} · Falhou {f} · Skip {s}\n")
        except queue.Empty:
            pass
        self.root.after(120, self._drenar_fila)

    def _salvar_log(self):
        """Exporta o log da execução para um .txt — útil pra anexar num
        relatório de bug ou guardar como evidência de auditoria."""
        caminho = filedialog.asksaveasfilename(
            title="Salvar log", defaultextension=".txt",
            initialfile=f"log_automacao_{datetime.now():%Y%m%d_%H%M%S}.txt",
            filetypes=[("Texto", "*.txt"), ("Todos os arquivos", "*.*")])
        if not caminho:
            return
        try:
            with open(caminho, "w", encoding="utf-8") as f:
                f.write(self.log_txt.get("1.0", "end"))
        except Exception as e:
            logger.exception("Falha ao salvar log em %s", caminho)
            messagebox.showerror("Erro", f"Não consegui salvar o log:\n{e}")

    def _log(self, txt):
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

# Arquitetura — QA Automation Suite (Automação Runner)

Organograma do `runner_gui.py`: um orquestrador central (thread principal /
GUI) e dois agentes de fundo, cada um controlando seus próprios subprocessos
e reportando de volta por uma fila (`queue.Queue`) que só o orquestrador lê.

```mermaid
flowchart TB
    subgraph MAIN["🧠 RunnerApp — Orquestrador (thread principal / GUI)"]
        UI["Tkinter UI\n(botões, Treeview, log, dashboard)"]
        FILA["self.fila (queue.Queue)\nponte thread-safe entre agentes e UI"]
        DRENAR["_drenar_fila()\nroda a cada 120ms via root.after\nconsome mensagens e atualiza a tela"]
        UI --> FILA
        FILA --> DRENAR
        DRENAR --> UI
    end

    subgraph AG1["🤖 Agente 1 — Execução de Specs (thread _worker)"]
        W1["_worker(specs)\num loop, um spec por vez"]
        P1["subprocess: cypress run --spec ...\n(um processo por spec, com timeout de 300s)"]
        W1 --> P1
        P1 --> W1
    end

    subgraph AG2["🤖 Agente 2 — Automation/Jira (thread _worker_jira)"]
        W2["_worker_jira(claude_cmd)"]
        P2A["subprocess: npm install\n(se node_modules não existir)"]
        P2B["subprocess: claude -p /jira-automate\n--dangerously-skip-permissions\n(timeout de 900s, pausável/retomável)"]
        W2 --> P2A --> W2
        W2 --> P2B --> W2
    end

    UI -- "Play tudo / Play (selecionados)" --> W1
    UI -- "Parar" --> P1
    UI -- "Automation" --> W2
    UI -- "Parar/Retomar (suspend/resume)" --> P2B
    W1 -- "fila.put(status/log/fim)" --> FILA
    W2 -- "fila.put(log/jira_fim)" --> FILA
```

## Pontos-chave

- **Orquestrador = `RunnerApp`**: única dona da fila, do estado (`rodando`,
  `rodando_jira`, `status_por_spec` etc.) e de tudo que toca a UI — os
  agentes nunca mexem em widgets diretamente, só mandam mensagem pela fila
  (regra de ouro do Tkinter: só a thread principal pode tocar a UI).
- **Agente 1 (specs)** — `_worker`/`play_tudo`/`play_selecionados`: roda
  `cypress run` sequencialmente, um processo Cypress por spec, com watchdog
  de timeout próprio (`SPEC_TIMEOUT_S`, 300s) que mata só aquele spec sem
  travar o lote inteiro.
- **Agente 2 (Automation)** — `_worker_jira`/`_buscar_jira`: primeiro roda
  `npm install` se `node_modules` não existir, depois o
  `claude -p /jira-automate --dangerously-skip-permissions`
  (watchdog `JIRA_TIMEOUT_S`, 900s). É o único agente que pode ser
  **pausado/retomado de verdade** (suspend/resume no SO, via
  `_suspender_ou_retomar_arvore`/ntdll), pelo botão "Parar"/"Retomar" ao
  lado de "Automation".
- Os dois agentes são **independentes entre si** — dá pra rodar specs e
  Automation ao mesmo tempo, cada um com seu próprio estado
  (`self.rodando` vs `self.rodando_jira`) e seus próprios botões.

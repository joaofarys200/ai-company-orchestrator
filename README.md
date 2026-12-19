# JARVIS OS

O **JARVIS OS** é um assistente e ambiente de trabalho desktop para Windows, focado em execução local e privacidade, construído com **Tauri 2, Rust, React e Python**.

A ideia é simples: em vez de teres um chatbot preso numa aba do browser, o JARVIS vive nativamente no teu computador e junta num só sítio o teu estudo, as tuas notas no Obsidian, o teu código, automações visuais, voz em tempo real e monitorização do sistema — correndo modelos locais via **Ollama (`qwen3.5:9b`)** com suporte opcional a **Gemini Live** para voz contínua.

---

## Interface Atual

<p align="center">
  <img src="./docs/assets/ui/01_orb_home.png" alt="JARVIS OS — Ecrã Inicial com Orb e Navegação Rápida" width="100%" />
</p>

<table>
  <tr>
    <td width="50%">
      <strong>Biblioteca e Ambiente de Estudo</strong><br />
      PDFs, aulas em vídeo/áudio, síntese local com <code>qwen3.5:9b</code>, notas Cornell, flashcards SM-2 e questionários.<br /><br />
      <img src="./docs/assets/ui/02_study_workspace.png" alt="JARVIS OS — Ambiente de Estudo" />
    </td>
    <td width="50%">
      <strong>Ecrã &amp; Ações (Computer Agent)</strong><br />
      Observação real do desktop Windows (Win32 / UIA / Browser) com planos de ação verificados e aprovação explícita.<br /><br />
      <img src="./docs/assets/ui/03_computer_agent.png" alt="JARVIS OS — Ecrã e Ações (Computer Agent)" />
    </td>
  </tr>
  <tr>
    <td colspan="2">
      <strong>Workflow Studio</strong><br />
      Automações visuais em grafo (DAG) com gatilhos agendados, geração assistida por IA e aprovações Human-in-the-Loop.<br /><br />
      <img src="./docs/assets/ui/04_workflows_studio.png" alt="JARVIS OS — Workflow Studio" />
    </td>
  </tr>
</table>

---

## O que o JARVIS já faz hoje

- **Ambiente de Estudo Local:** Importa PDFs, apresentações, documentos Word e gravações de aulas (áudio/vídeo) para gerar resumos estruturados, notas Cornell, flashcards (SM-2) e questionários inteiramente no teu PC com `qwen3.5:9b`.
- **Ligação ao Obsidian:** Associa um vault Obsidian existente para pesquisa semântica (RAG), organização e melhoria controlada de notas com snapshots de segurança.
- **Workflow Studio:** Construtor visual de automações em grafo (DAG) com gatilhos, aprovações manuais e criação assistida por IA.
- **Workspace de Código:** Editor Monaco integrado, pré-visualização em sandbox e edição cirúrgica de código baseada em AST (`tree-sitter`) com rollback automático.
- **Voz em Tempo Real e Consola:** Consola rápida (`Ctrl+J`), alternância *Hands-Free / Push-to-Talk* (`Alt+Space`) e interação por voz contínua via Gemini Live, sempre com confirmação explícita antes de ações sensíveis.
- **Controlo Assistido e Segurança (Sentinel):** Automação no computador (UIA/Win32 e browser CDP) protegida por um sistema de permissões *Human-in-the-Loop* em Rust e monitorização de processos, portas e tarefas do Windows.

---

## O que esperar nas próximas atualizações

O objetivo do JARVIS OS é evoluir de uma aplicação de produtividade para um verdadeiro **co-piloto de sistema operativo**, combinando privacidade local com o melhor da nova geração de agentes de IA:

- **Co-Piloto de Ecrã em Tempo Real (estilo Skydive):** Passar de capturas isoladas para perceção contínua do ecrã em baixa latência com voz em direto e **overlays transparentes sobre o Windows**. O JARVIS poderá tanto apontar e guiar-te passo a passo por cima de qualquer aplicação como executar tarefas por ti — devolvendo o controlo no instante em que falares ou mexeres o rato.
- **Ecossistema MCP, Plugins e Conectores Externos:** Suporte nativo ao *Model Context Protocol* (MCP) e a *skills* instaláveis para ligar o JARVIS às ferramentas que usas todos os dias — como **Canva** (gerar e editar apresentações ou flyers a partir das tuas notas/estudo), **Google Workspace** (Docs, Drive, Calendar, Gmail), **Notion**, **Figma** e **GitHub**.
- **UI Generativa e Mini-Apps Interativas na Conversa:** Em vez de respostas presas a blocos de texto, permitir que o assistente e os conectores MCP renderizem **widgets e interfaces interativas diretamente no painel** (pré-visualização editável de designs, gráficos interativos, agendas, diffs visuais e controlos em tempo real).
- **Orquestração Paralela de Subagentes (*Agent Swarms*):** Capacidade de decompor pedidos grandes em vários subagentes a trabalhar em simultâneo em contextos isolados (um a pesquisar, outro a escrever código, outro a validar no browser e outro a preparar o documento final), com acompanhamento ao vivo.
- **Agentes Proativos em Segundo Plano:** Automações agendadas ou disparadas por eventos do PC a correr discretamente na *system tray* (por exemplo, preparar briefings diários, sintetizar aulas gravadas automaticamente ou monitorizar alterações em projetos) acessíveis por atalho global em qualquer ecrã.
- **Nova Interface Unificada e Experiência Desktop Nativa:** Evolução contínua do redesign minimalista centrado na Orb, com atualizações automáticas via GitHub Releases, assinatura de instaladores Windows e controlo rápido global a partir de qualquer janela.

---

## Dependências e Requisitos

### Requisitos do sistema (para correr a partir do código)
- **Sistema Operativo:** Windows 10 ou Windows 11 (com **WebView2**, já incluído no Windows 11)
- **Ollama** com o modelo `qwen3.5:9b` (~6,6 GB; recomendada GPU com 8 GB de VRAM para execução fluida)
- **Node.js** 20+ e `npm`
- **Rust** (toolchain estável MSVC via `rustup`)
- **Python** 3.14

### Stack principal
- **Desktop e Core:** Tauri 2, Rust (`tokio`, `rusqlite`, `axum`), Tauri IPC, *System Tray* e instância única
- **Frontend:** React 19, TypeScript, Vite, Tailwind CSS, Monaco Editor e PDF.js
- **Workers Locais (Python):** `httpx`, `faster-whisper`, `PyMuPDF`, `tree-sitter`, `sounddevice`, `webrtcvad` e `playwright` (desenvolvimento/QA)

*(Avisos de licenças de terceiros, incluindo PyMuPDF e FFmpeg, em [THIRD_PARTY_LICENSES.md](./THIRD_PARTY_LICENSES.md).)*

---

## Como Instalar e Executar

### 1. Instalar o Ollama e descarregar o modelo local
Instala o [Ollama](https://ollama.com/download) e descarrega o modelo base usado pelo JARVIS:

```powershell
ollama pull qwen3.5:9b
ollama serve
```

### 2. Clonar o repositório e configurar o ambiente

```powershell
git clone https://github.com/joaofarys200/ai-company-orchestrator.git
cd ai-company-orchestrator
Copy-Item .env.example .env
```

> As funcionalidades locais (Estudo, Obsidian e modelos via Ollama) funcionam offline sem chaves externas. Para ativar voz em tempo real via Gemini Live ou modelos na cloud, adiciona a tua `GEMINI_API_KEY` no ficheiro `.env`.

### 3. Instalar dependências (Python, Frontend e Tauri)

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install -r requirements.txt

npm install
npm install --prefix frontend
```

### 4. Arrancar a aplicação em desenvolvimento

```powershell
npm run dev
```

### 5. Gerar instaladores Windows (opcional)
Empacota o runtime Python autónomo e gera os instaladores nativos `.msi` e `.exe` (NSIS):

```powershell
.\venv\Scripts\python.exe scripts/prepare_python_runtime.py
npm run tauri:build -- --bundles msi,nsis
```

---

## Documentação Técnica

Para quem quiser explorar a arquitetura interna, os diagramas do sistema e as garantias de segurança:

- [Arquitetura do Sistema](./ARCHITECTURE.md)
- [Mapa do Projeto](./docs/PROJECT_MAP.md)
- [Segurança e Fronteiras de Confiança](./SECURITY.md)
- [Guia de Contribuição](./CONTRIBUTING.md)
- [Licenças de Terceiros](./THIRD_PARTY_LICENSES.md)

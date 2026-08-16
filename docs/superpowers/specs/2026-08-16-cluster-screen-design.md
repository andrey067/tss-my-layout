# Design: Tela CLUSTER — Deployments dinâmicos

**Data:** 2026-08-16
**Projeto:** `homelab/tss` (LCD Dashboard 3.5")
**Status:** Aprovado pelo usuário

## Resumo

Nova tela no dashboard de 3.5" que percorre **dinamicamente** todos os
deployments do cluster Kubernetes, mostrando **um deployment por vez** com
detalhes de saúde (réplicas, restarts, CPU/memória, motivo de erro). A lista
de deployments é re-escaneada a cada rotação: deployments que entram ou saem
não travam o processo — apenas ajustam a rotação.

A tela alterna com a tela de Resources existente (rotação entre telas).

## Objetivos

- Exibir saúde de cada deployment do cluster em uma tela de 480×320.
- Percurso automático: 1 deployment por vez, avançando a cada N segundos.
- Dinâmico: adicionar/remover deployments não pode travar nem quebrar a rotação.
- Reutilizar o estilo visual existente (paleta roxa/verde, barras, header/footer).

## Fonte de dados

`kubectl` via subprocess — funciona como usuário `homelab` sem auth e sem
dependência do Prometheus/Grafana (validado em 2026-08-16):

| Comando | Dado coletado |
|---------|---------------|
| `kubectl get deploy -A -o json` | Lista de deployments: nome, namespace, `ready`/`available`/`spec` replicas, imagens, condições (`Available`, `Progressing`) |
| `kubectl get pods -A -o json` | Restarts dos pods, agrupado por deployment (via `ownerReferences`) |
| `kubectl top pods -A` | CPU/memória por pod (saída texto), agregado por deployment |

- Parsing dos deployments/pods via **JSON** (robusto). `kubectl top pods`
  não tem saída JSON, então é parseado como texto.
- Chamadas com **timeout** para nunca pendurar o loop do dashboard.

## Arquitetura

Novo arquivo: `cluster_screen.py` — mesmo padrão do `system_resource.py`.

**Unidades (isolamento/testabilidade):**

1. **Parsers (funções puras, testáveis sem kubectl):**
   - `parse_deployments(json_str) -> list[DeploymentInfo]`
   - `parse_top_pods(text) -> dict[pod, (cpu_m, mem_mi)]`
   - `aggregate_restarts(pods_json) -> dict[deployment, int]`
   - `merge(...)` junta deployment + restarts + top em um único registro.
2. **Coletor:** `collect_cluster() -> list[ClusterDeployment]` — executa os 3
   `kubectl` com timeout e monta a lista. Retorna `None`/lança em falha para a
   tela decidir exibir "CLUSTER OFFLINE".
3. **`ClusterScreen` (classe):** guarda a lista atual, índice atual e timestamps.
   Método `render()` decide se deve re-scanar, avançar índice ou re-renderizar.
4. **`render_cluster_frame(deploy, idx, total, version)`:** função pura que
   desenha o frame de um deployment (recebe o registro, não chama kubectl).

**Modificações no `screen.py`:**
- Rotação entre telas: alterna `Resources` ⇄ `Cluster` baseado em
  `RESOURCES_SCREEN_SECONDS` e `CLUSTER_SCREEN_SECONDS` (novos env vars).
- O loop do `run_dashboard()` passa a delegar a tela ativa; o restante
  (reconexão serial, tratamento de erro de serial) permanece igual.

## Layout (480×320, um deployment por vez)

```
┌────────────────────────────────────────────┐
│▌▌ CLUSTER         27 DEPLOYS  v1.2.0      │  header roxo + contador
├────────────────────────────────────────────┤
│  docs-site              [READY]   3/27     │  nome (truncado) + chip status + posição
│  ns: docs                                   │
│  ●●○○○▌  AVAIL 1/1                         │  barra de réplicas
│  CPU  42m   ▓▓▓▓░░░░░ 8%                   │  barra + valor
│  MEM  512Mi ▓▓▓░░░░░░░ 47%                 │
│  RESTARTS  4  ▓▓▓▓░░░░░░░░  ↑ 2h31m        │  restarts + uptime
│                                             │
│  ⚠ ImagePullBackOff                         │  só quando não-ready
├────────────────────────────────────────────┤
│ ● 18:23:45   CLUSTER  2026-08-16           │  footer
└────────────────────────────────────────────┘
```

**Elementos:**
- **Header:** título roxo `CLUSTER`, contador total de deployments (verde), versão.
- **Nome:** `FONT_BIG`, truncado com reticências se longo.
- **Chip status:** `READY` (verde) / `AVAILABLE` (verde) / `PROGRESSING`
  (amarelo) / `DEGRADED` (vermelho), derivado das condições do deployment.
- **Réplicas:** barra `ready/total` via `draw_bar`.
- **CPU/MEM:** barras + valores de `kubectl top` (m, Mi), cor por nível de uso
  (`usage_color`).
- **Restarts:** contador (0=verde, ≥1=laranja, ≥5=vermelho) + uptime.
- **Erro:** linha `⚠ <reason>` (ImagePullBackOff, CrashLoopBackOff,
  ErrImagePull) apenas quando o deployment não está pronto.
- **Progresso:** `3/27` no header.

## Rotação

- `RESOURCES_SCREEN_SECONDS` (padrão 20) — tempo da tela Resources.
- `CLUSTER_SCREEN_SECONDS` (padrão 40) — tempo percorrendo deployments.
- `DEPLOY_ROTATE_SECONDS` (padrão 5) — segundos por deployment.
- Ao entrar no bloco Cluster, faz re-scan da lista (`collect_cluster()`).
- Volta para Resources quando **qualquer um** ocorrer primeiro: o bloco
  Cluster atingiu `CLUSTER_SCREEN_SECONDS` **ou** a lista foi percorrida por
  completo.

## Comportamento dinâmico (sem travar)

- **Re-scan a cada rotação:** a lista é recapturada quando o Cluster inicia.
  Deployments que entram aparecem; os que saem deixam de aparecer.
- **Índice seguro:** ao avançar, usa `idx % len(lista)`; se a lista crescer,
  a rotação simplesmente percorre mais itens.
- **Falha do kubectl:** se o comando falhar (cluster fora, timeout), renderiza
  `CLUSTER OFFLINE` + motivo e tenta novamente no próximo ciclo — nunca lança
  exceção que derrube o processo.
- **Timeout:** todas as chamadas `kubectl` com `timeout=`; falha vira estado
  OFFLINE, não travamento.

## Tratamento de erros

| Cenário | Comportamento |
|---------|---------------|
| kubectl não encontrado | Estado OFFLINE, motivo exibido, retry no próximo ciclo |
| kubectl timeout | Estado OFFLINE, retry |
| Deployment some no meio da rotação | Avança para o próximo índice da lista atual |
| Lista vazia | Mostra "no deployments found" e aguarda re-scan |
| Erro de renderização | `screen.py` já trata com try/except e continua o loop |

## Testes

Extensão do `tests/smoke_test.py` existente (roda no CI sem display físico):

- `test_render_cluster_frame_size` — frame renderiza em (W, H) com dados mock.
- `test_parse_deployments` — parse de amostra JSON com 2-3 deployments,
  incluindo um não-ready.
- `test_parse_top_pods` — parse de amostra de texto do `kubectl top`.
- `test_aggregate_restarts` — agregação de restarts por deployment.
- `test_rotation_wraps` — `ClusterScreen` com lista mock: avança, faz wrap e
  re-scan ao completar o bloco.
- `test_collect_failure_handling` — coletor com mock de falha não lança.

O CI existente (`ruff check`, `py_compile`, `python -m unittest tests/smoke_test.py`)
permanece.

## Configuração (novos env vars)

Adicionadas a `.env.example` e ao `.env` de produção (no host, via rsync
o `.env` é preservado — deploy exclui `.env`):

```
RESOURCES_SCREEN_SECONDS=20
CLUSTER_SCREEN_SECONDS=40
DEPLOY_ROTATE_SECONDS=5
```

## Fora de escopo (YAGNI)

- Sparklines de histórico (CPU/mem ao longo do tempo) — fase posterior, usaria Prometheus.
- Uso do Grafana como fonte de dados (renderer de imagem não instalado; inviável em 480×320).
- Telas para Namespace/Pod individuais.
- Priorização/pausa em unhealthy.

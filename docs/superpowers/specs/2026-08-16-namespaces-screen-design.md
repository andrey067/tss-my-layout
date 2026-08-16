# Design: Tela NAMESPACES — namespaces dinâmicos com visuais tipo tuning-smart-screen-python

**Data:** 2026-08-16
**Projeto:** `homelab/tss` (LCD Dashboard 3.5")
**Status:** Aprovado pelo usuário

## Resumo

Substituição da tela CLUSTER (deployments) por uma tela **NAMESPACES** que
percorre dinamicamente os namespaces do cluster Kubernetes, um por vez, em
auto-rotate. Cada namespace é mostrado com: gauge radial de saúde (RADIAL),
nome em texto bold (TEXT), barras finas mono para CPU/MEM/prontidão (GRAPH),
sparkline de CPU (LINE_GRAPH) e restarts — estilos inspirados no projeto
[`mathoudebine/turing-smart-screen-python`](https://github.com/mathoudebine/turing-smart-screen-python)
(nas formas RADIAL, GRAPH, TEXT e LINE_GRAPH).

A lista de namespaces é re-escaneada a cada rotação via `kubectl get ns -o
json`: namespaces que entram/saem não travam o processo.

## Objetivos

- Exibir saúde de cada namespace do cluster em 480×320, um por vez.
- Agregar por namespace: deployments saudáveis, pods ready, CPU/mem, restarts.
- Usar os 4 modos visuais de exibição do repo de referência.
- Dinâmico: adicionar/remover namespace não pode travar nem quebrar a rotação.
- Remover a query de ReplicaSets (agregação por namespace dispensa `rs.json`).

## Fonte de dados

`kubectl` via subprocess, usuário `homelab`, sem auth e sem Prometheus.

| Comando | Dado coletado |
|---------|---------------|
| `kubectl get ns -o json` | Lista oficial de namespaces (fonte da rotação, ordenada) |
| `kubectl get deploy -A -o json` | Deployments por namespace (ready/available/replicas/condições) |
| `kubectl get pods -A -o json` | Restarts + estado por pod, agrupado por `metadata.namespace` |
| `kubectl top pods -A --no-headers` | CPU/mem por pod, agregado por namespace |

- **`rs.json` removido** — 4 chamadas por rotação (antes 5).
- Chamadas com timeout para nunca pendurar o loop.
- Namespaces filtrados da rotação: `kube-node-lease`, `kube-public` são
  excluídos. `kube-system`, `default` e demais namespaces com deployments
  permanecem. Namespaces vazios (sem deployment) são exibidos como "info only".

## Arquitetura

Modificações em `cluster_screen.py` (a tela CLUSTER atual vira NAMESPACES).

**Unidades (isolamento/testabilidade):**

1. **Parsers (puros, sem kubectl):**
   - `parse_namespaces(ns_json) -> list[str]` — nomes ordenados, filtrados.
   - `parse_pods_by_namespace(pods_json) -> dict[pod_name,
     tuple[namespace, restarts, error_reason, created]]` — agrupa por
     `metadata.namespace` (não precisa de `rs.json`).
   - Reutiliza `parse_deployments`, `parse_top_pods`,
     `parse_node_allocatable` existentes. `parse_pods` e `parse_pods` antigos
     (que dependiam de `rs.json`) são removidos.
2. **`NamespaceInfo` (dataclass):**
   `name, total_deploys, healthy_deploys, ready_pods, total_pods, restarts,
   cpu_m, mem_mi, node_cpu_m, node_mem_mi, error_reason`.
   - Propriedade `health_pct` = `healthy_deploys / total_deploys * 100`;
     `None` quando `total_deploys == 0`.
3. **`aggregate_namespaces(namespaces, deployments, pods, top, node_cpu_m,
   node_mem_mi) -> list[NamespaceInfo]`** — soma restarts/CPU/mem por
   namespace (pods agrupados por `parse_pods_by_namespace`); healthy =
   `available == replicas` sem estado de erro; primeiro
   motivo de erro encontrado vira `error_reason`.
   - Entradas de `parse_top_pods` (chave = nome do pod) são associadas ao
     namespace via `parse_pods_by_namespace` para somar CPU/mem no namespace
     correto.
4. **`collect_namespaces() -> tuple[list[NamespaceInfo], str]`** — executa os
   4 kubectl com timeout, monta e retorna `(lista, "")` ou `([], motivo)`.
5. **`NamespaceScreen` (classe)** — estado de rotação, `reset()`,
   `finished()`, `_advance()`, `render()`. Mantém o histórico da sparkline de
   CPU: `deque(maxlen=60)`, alimentado pela amostragem de `cpu_m` de cada poll.
6. **Render (puros):**
   - `render_namespace_frame(info, idx, total, version)`
   - `render_namespace_offline(reason, version)`
   - Helpers de desenho: `draw_radial_gauge(draw, cx, cy, r, pct, color)` (anel
     segmentado com texto central bold), barras finas, sparkline (reutiliza
     `draw_sparkline` de `shared.py` quando aplicável).

**Modificações em `screen.py`:**
- `ClusterScreen` → `NamespaceScreen`; header muda para `NAMESPACES`.
- Env vars renomeadas com fallback (ver Configuração).

## Layout (480×320, um namespace por vez)

```
┌────────────────────────────────────────────┐
│▌▌ NAMESPACES       14 NS       v1.2.0      │  header roxo + contador + versão
├────────────────────────────────────────────┤
│                                            │
│   [gauge radial]    argocd                 │  gauge saúde (esquerda) + nome (bold)
│     ◠◡◠ 82%         ns: argocd  3/14      │  + posição
│                                            │
│   DEPLOYS 5/6      [DEGRADED]              │  texto bold + chip status
│   PODS    7/7      ready                    │  texto
│                                            │
│   CPU  828m  ▓▓▓░░░░░░░  2%                │  barras finas mono (estilo GRAPH)
│   MEM  812Mi ▓▓▓░░░░░░░  5%                │
│   REST  12                                  │
│   ┌───────────────────────────────┐        │
│   │  ▂▄▆█▆▄▂ sparkline de CPU    │        │  LINE_GRAPH (histórico dos polls)
│   └───────────────────────────────┘        │
├────────────────────────────────────────────┤
│ ● 18:23:45   NAMESPACES  2026-08-16        │  footer
└────────────────────────────────────────────┘
```

**Elementos:**
- **Header:** `NAMESPACES` roxo + contador total de namespaces da lista
  filtrada (verde) + versão + posição `x/total`.
- **Gauge radial** (esquerda, ~120px): anel segmentado com % de saúde;
  verde ≥100% ou sem deploys, amarelo parcial, vermelho 0%; valor central em
  texto bold. Namespace sem deploy → mostra `--`.
- **Nome:** `FONT_BIG`, truncado; `ns: <nome>` + `x/total` abaixo.
- **DEPLOYS `h/t`:** texto bold + chip `[READY]`/`[DEGRADED]`/`[PROGRESSING]`.
- **PODS `r/t`:** ready/total do namespace.
- **Barras finas mono** (altura ~6px): CPU `m` + %, MEM `Mi` + % usando
  `usage_color`; base no node allocatable.
- **RESTARTS:** total do namespace, colorido por severidade (0=verde, ≥1=
  laranja, ≥5=vermelho).
- **Sparkline de CPU:** histórico dos `kubectl top` polls (`deque(60)`).
- **Erro:** motivo do 1º componente com problema quando `DEGRADED`.

## Rotação

- `RESOURCES_SCREEN_SECONDS` — tempo da tela Resources (inalterado).
- `NAMESPACES_SCREEN_SECONDS` (padrão 40) — tempo no bloco NAMESPACES.
- `NS_ROTATE_SECONDS` (padrão 5) — segundos por namespace.
- Leitura com fallback: se as vars novas não existirem, usa
  `CLUSTER_SCREEN_SECONDS` e `DEPLOY_ROTATE_SECONDS` (compatibilidade com
  `.env` existente).
- Ao entrar no bloco NAMESPACES, re-scan (`collect_namespaces()`).
- Volta para Resources quando ocorrer **o primeiro** de: bloco atingiu
  `NAMESPACES_SCREEN_SECONDS` **ou** lista percorrida por completo.

## Comportamento dinâmico (sem travar)

- Lista de namespaces recapturada a cada rotação (`kubectl get ns -o json`).
- Índice seguro `idx % len(lista)`; lista crescendo = percorre mais itens.
- Namespaces filtrados: `kube-node-lease` e `kube-public` são excluídos.
- Namespace sem deployment: exibido, gauge `--`, sem DEGRADED.
- Falha kubectl → `NAMESPACES OFFLINE` + motivo, retry no próximo ciclo,
  nunca lança exceção para derrubar o processo.

## Tratamento de erros

| Cenário | Comportamento |
|---------|---------------|
| kubectl não encontrado | OFFLINE + motivo, retry no próximo ciclo |
| kubectl timeout | OFFLINE, retry |
| Namespace some no meio da rotação | Avança para o próximo índice da lista atual |
| Lista vazia | "no namespaces found" e aguarda re-scan |
| Namespace sem deployments | Gauge `--`, sem chip DEGRADED |
| Erro de renderização | `screen.py` trata com try/except e continua |

## Configuração (novas env vars)

`.env.example`:

```
NAMESPACES_SCREEN_SECONDS=40
NS_ROTATE_SECONDS=5
```

Compatibilidade: `CLUSTER_SCREEN_SECONDS` e `DEPLOY_ROTATE_SECONDS` continuam
sendo lidas como fallback se as novas não estiverem definidas (não quebra
`.env` de produção existente).

## Testes

Extensão de `tests/smoke_test.py` (roda no CI sem display físico):

- `parse_namespaces` — ordenação + filtro de `kube-node-lease`/`kube-public`.
- `parse_pods_by_namespace` — substitui o antigo `test_parse_pods_maps_rs_to_deployment`: verifica agrupamento por `metadata.namespace`. O parser `parse_pods` e seu teste são removidos.
- `aggregate_namespaces` — dados mock de 2 namespaces: 1 saudável, 1 com
  deploy não-ready e pod com erro; verifica somas de restarts/CPU/mem, health
  pct e `error_reason`.
- `health_pct` — `None` quando sem deploys.
- `draw_radial_gauge` — renderiza dentro do canvas; frame `(W, H)`.
- `render_namespace_frame` — tamanho; com e sem sparkline.
- `render_namespace_offline` — tamanho.
- `NamespaceScreen` — rotação avança/faz wrap; `finished()`; env fallback
  (variáveis novas e antigas); sparkline acumula `cpu_m` dos polls.
- Suíte existente (Resources/calibração) continua passando.

## Fora de escopo (YAGNI)

- Sparklines por deployment (mantém apenas CPU agregada do namespace).
- Fonte de histórico com Prometheus (usa polls do `kubectl top`).
- Drill-down deployment por namespace.
- Família de telas por namespace (detalhe por pod/componente).
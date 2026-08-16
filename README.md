# LCD Dashboard (Resources)

Baseado em `usb-lcd-dashboard`, reduzido para **1 tela**:

1. **Resources (default landscape)** — CPU, memória, temperatura, disco, rede e uptime.

## Requisitos

- Python 3.8+
- Display USB 3.5" (Turing Smart Screen Rev A / CH340)

## Instalação

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Opcional com `uv`:

```bash
uv venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env
```

## Configuração

No `.env`:

- `REFRESH_INTERVAL`
- `DISPLAY_MODE` (`reverse_landscape` recomendado)
- `CALIBRATION_MODE` (`true` para tela de calibração visual)
- `ORIENTATION_MODE` (`true` para rodar o teste de orientação do `screen_orientation.py`)

## Executar

```bash
./.venv/bin/python main.py
```

Ao iniciar, o `main.py` agora finaliza automaticamente processos antigos que ainda estao com a porta USB do display aberta (ex.: `/dev/ttyACM0`) antes de subir o dashboard.

Se quiser executar sem venv:

```bash
python3 main.py
```

## Organização do código

- `main.py`: entrypoint
- `screen.py`: loop principal
- `layout.py`: layouts compartilhados (calibração/orientação)
- `system_resource.py`: coleta/render de recursos do sistema
- `cluster_screen.py`: coleta/render de namespaces do cluster Kubernetes (via `kubectl`), com gauge radial de saúde, barras, restarts e sparkline de CPU
- `shared.py`: driver serial, cores, fontes e helpers de desenho

### Rotação entre telas

O dashboard alterna automaticamente entre a tela **Resources** e a tela
**NAMESPACES** (que percorre os namespaces do cluster, um por vez). Configure
no `.env`:

- `RESOURCES_SCREEN_SECONDS` (padrão `20`) — tempo da tela Resources
- `NAMESPACES_SCREEN_SECONDS` (padrão `40`) — tempo percorrendo os namespaces
- `NS_ROTATE_SECONDS` (padrão `5`) — segundos por namespace

Para compatibilidade, as vars antigas `CLUSTER_SCREEN_SECONDS` e
`DEPLOY_ROTATE_SECONDS` ainda são lidas como fallback quando as novas não
estiverem definidas.

A tela NAMESPACES usa `kubectl` (lê namespaces, deployments, pods e `kubectl
top pods`), portanto o usuário que roda o serviço precisa de permissão de
leitura no cluster. A lista é re-escaneada a cada rotação: namespaces
adicionados ou removidos aparecem/somem sem travar o processo. Os visuais
(gauge radial, barras finas e sparkline) são inspirados no projeto
[`mathoudebine/turing-smart-screen-python`](https://github.com/mathoudebine/turing-smart-screen-python).

## Rodar automaticamente no boot (systemd)

Instale o serviço para iniciar em background a cada boot:

```bash
chmod +x install_systemd_service.sh
sudo ./install_systemd_service.sh install
```

Comandos úteis:

```bash
journalctl -u tss-my-layouts.service -f
sudo ./install_systemd_service.sh start
sudo ./install_systemd_service.sh stop
sudo ./install_systemd_service.sh restart
sudo ./install_systemd_service.sh status
```

O script `install_systemd_service.sh` agora também finaliza processos que ainda estejam usando a porta USB do display antes de `install`, `start` e `restart`.

Notas importantes do serviço:

- O unit usa `ExecStart=/usr/bin/python3 /home/fedora/tss/main.py` para evitar falhas `203/EXEC` com path do venv em alguns ambientes.
- O `main.py` e `shared.py` carregam `.env` diretamente, então o unit não usa `EnvironmentFile=` (evita erro `Failed to load environment files: Permission denied`).
- Se a tela travar, rode `journalctl -u tss-my-layouts.service -f` para ver logs em tempo real.

## Troubleshooting

- **Tela invertida**: ajuste `DISPLAY_MODE` no `.env` (`reverse_landscape` ou `landscape`) e reinicie o serviço.
- **Tela bugando/atualizando errado**: confirme que só existe 1 processo usando `/dev/ttyACM0`.

Comandos de diagnóstico rápidos:

```bash
systemctl status tss-my-layouts.service --no-pager -l
journalctl -u tss-my-layouts.service -f
```

Se o display USB não estiver conectado no boot, o processo agora aguarda a conexão e só inicia os dashboards quando o monitor for detectado.

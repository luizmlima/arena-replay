# Operação automática — piloto local Ubuntu 24.04

## Escopo
Dell, usuário `arena`, checkout `/home/arena/Documents/arena-replay`.
Não instalar durante benchmark. Não iniciar duas instâncias sobre o mesmo storage.
Antes: testes aprovados, `uv sync --locked`, `cd frontend && npm ci && npm run build`.
A API piloto serve o build React em `/` (QR futuro: `/?court=court01`) e API
na mesma origem, porta 8000, exclusivamente loopback. Admin separado em 8001.
Pagamento simulado DESLIGADO por padrão; não há Pix real. Não publicar nem
encaminhar portas. Não usar banco piloto para vendas. A API incorpora o worker
simulado; não iniciar worker separado. Compose inalterado. Gravador usa RTSP
local de teste; câmeras físicas exigirão configuração.

## Instalar depois do benchmark
Verificar `git status --short`, `pgrep -af 'recorder[.]benchmark'`, encerrar
servidores manuais, confirmar 8000/8001 livres (`sudo ss -lntp`).

```sh
cd ~/Documents/arena-replay
sudo docker compose up -d --pull never mediamtx
bash infrastructure/scripts/install-pilot-services.sh
```

O instalador só copia unidades e configuração inicial, não habilita nem inicia.
Preserva configuração existente. Ambiente `/etc/arena-replay/pilot.env` (0600).
Para piloto com pagamento simulado, usar banco sem dados comerciais, somente
local, editar explicitamente `ARENA_TEST_PAYMENTS=1` com `sudoedit`; manter
`ARENA_PUBLIC_MODE=0`. Configurar senha administrativa se ainda não houver
(`uv run --locked python -m backend.admin_auth`). Nunca compartilhar credenciais.

```sh
sudo systemctl start arena-replay.target
bash infrastructure/scripts/pilot-status.sh
curl -fsS http://127.0.0.1:8000/ >/dev/null
```

Após validar os serviços, habilitar inicialização:

```sh
sudo systemctl enable arena-replay.target
```

Docker usa política de restart do compose. Quatro serviços reiniciam após saída
anormal em 15 s. API com um processo e encerramento gracioso até 15 min;
gravador e manutenção até 2 min. Gravador segue janela 18h–00h por padrão;
manutenção às 04h America/Fortaleza, tentativas até 17h45. Backup verificado
precede limpeza diária. Serviço também aplica expiração periódica dos exports.
Nenhuma restauração automática ou purge de emergência. Se banco/backup falhar,
investigar, não reinicializar banco vazio. Reserva de 30 GiB para gravação é
provisória: gravador para e tenta novamente; não é quota rígida de todos writers.
Health HTTP não confirma saúde da câmera ou pagamento.

Acesso privado pelo Pop!_OS: `ssh -L 18000:127.0.0.1:8000 -L 18001:127.0.0.1:8001 arena`.
Abrir localhost:18000 e localhost:18001/admin. Não usar `-g` nem compartilhar.

## Diagnóstico e parada

```sh
bash infrastructure/scripts/pilot-status.sh
sudo journalctl -u arena-recorder -u arena-maintenance --since today --no-pager -n 100
sudo journalctl -u arena-api -u arena-admin --since today --no-pager -n 100
sudo systemctl stop arena-replay.target
sudo systemctl disable arena-replay.target
```

Logs em journald, access log HTTP desativado para evitar registrar links privados.
Cada unidade limita taxa a 200 mensagens/30s. Verificar `journalctl --disk-usage`;
limites globais de tamanho ainda devem ser definidos na instalação. Não publicar
logs sem revisão. Validar reinício, encerramento FFmpeg, reboot físico, GPU e
confinamento no Dell. Rollback: parar/desabilitar target, remover apenas os cinco
arquivos instalados em /etc/systemd/system, daemon-reload. Não remover dados.

## HD externo — somente após instalação física
Somente `storage/recordings` será ponto de montagem real, nunca symlink. Banco,
previews, exports e temporários ficam no SSD. Instalador não cria fstab, não
formata, não migra. Parar serviços; identificar UUID via `lsblk -f`, verificar
filesystem e dados. Usar montagem por UUID, com diretório subjacente vazio
root:root modo 000 para impedir fallback ao SSD; usuário arena deve ter acesso
à raiz MONTADA. Não alterar permissões do volume errado. Criar no disco montado
`.arena-recordings-id` com identificador aleatório único e configurar o mesmo
em `ARENA_RECORDINGS_MOUNT_ID`. Confirmar com `findmnt -M`. Guard exige mount
real e marcador correspondente; aplica-se a gravação, novas operações API e
manutenção via lock. Gravador verifica a cada 2s, encerra se detectar ausência.
I/O já em curso pode falhar; remoção abrupta não tem recuperação garantida.
Na instalação, adicionar `RequiresMountsFor=` e `BindsTo=`/`After=` da unidade
.mount correta a cada serviço (gerar via `systemd-escape -p --suffix=mount`).
Validar com systemd-analyze verify; testar perda controlada com dados sintéticos.
Não inventar UUID nem aplicar configuração de disco agora.

## Backups
Snapshots SQLite existentes têm checksum e integrity_check, 14 diários retidos.
Cópia no SSD não protege de perda do SSD. Segunda cópia em mídia independente
necessária antes de vendas. Não inclui vídeos ou senha administrativa. Não
apontar backup a volume removível sem validar montagem. Para ensaio isolado,
`uv run --locked python -m recorder.backup --list` e `--restore-latest` (dry-run).
Ensaio de restauração real somente em diretório temporário privado, com origem
de backup explícita e `--storage` apontando ao diretório de teste; não sobrescrever
produção. Ver docs/backup-and-replay-v0.1.md.

Opcional: `infrastructure/systemd/journald-arena.conf.example` propõe limites
GLOBAIS do host (500 MiB persistentes, 100 MiB em RAM, até 14 dias). Não é
instalado automaticamente; revisar configuração atual com
`systemd-analyze cat-config systemd/journald.conf` antes de decidir. Não implica
limite rígido instantâneo nem exclusão de arquivos ativos.

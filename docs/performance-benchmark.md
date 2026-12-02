# Arena Replay — desempenho e estabilidade (Linux)

Os testes sintéticos não certificam o desempenho com câmeras físicas. O cenário inicial usa quatro streams H.264, 1920×1080, 30 FPS, aproximadamente 4 Mbps por stream, GOP de 2 s, sem áudio. São **hipóteses de teste**, não especificações confirmadas de uma câmera. O vídeo de teste é pré-codificado antes do início da medição; os quatro publicadores FFmpeg usam `-c:v copy` e `-re`. O gravador existente também copia o stream para TS. A API gera prévias com marca d'água e reencoda os vídeos das compras pelo código comercial atual, em um banco de teste separado. O tráfego RTSP usa MediaMTX e loopback, não a rede física PoE. O padrão visual sintético é repetitivo e não mede nitidez da bola, ruído de pouca luz, VBR, perdas, latência real ou complexidade de cenas reais.

## Preparação

Execute na raiz do repositório. Pare o simulador anterior, o gravador, os backends, o frontend e a manutenção para não misturar as cargas. Inicie apenas o Docker/MediaMTX:

```sh
sudo systemctl start docker
sudo docker compose up -d
```

O benchmark inicia publicadores próprios, gravador e API em `127.0.0.1:8765`. Não usa a senha administrativa, pedidos, gravações, backups ou configurações existentes. Cria uma pasta nova `storage/benchmarks/run-.../` com dados e logs de teste. Não exponha a porta 8765. A configuração MediaMTX deve permitir publicação nos paths únicos `bench-.../court01` etc.; se sua configuração só permite court01–04, pare **todos** os outros publicadores e use `--standard-paths` somente no ambiente de desenvolvimento. Não use esse parâmetro em uma arena com câmeras ativas.

## Etapas

1. Teste inicial (15 min, segmentos de 60 s, prévia e pedido de 30 s simultâneos, repetição aproximadamente a cada dois minutos):

```sh
uv run python -m recorder.benchmark --minutes 15 --bitrate-mbps 4
```

2. Após analisar o relatório, repita com `--bitrate-mbps 8` (cenário de maior tráfego, não necessariamente uma imagem mais difícil de comprimir). Para testar uma compra de hora completa com uma hora de gravação efetiva, execute separadamente:

```sh
uv run python -m recorder.benchmark --minutes 130 --bitrate-mbps 4 --full-hour
```

O teste aguarda uma hora alinhada completa no relógio, depois compra/processa o vídeo junto de uma prévia. O ensaio continua após os 130 minutos caso a última tarefa ainda esteja em andamento, respeitando o tempo de espera de processamento. Limite de espera de uma hora completa: 30 minutos após confirmar o pagamento; não é uma meta comercial. A compra de hora completa de 1080p pode exigir otimização posterior.

3. Ensaio contínuo de estabilidade por 72 horas (somente depois de avaliar os testes curtos):

```sh
systemd-inhibit --what=sleep:idle --why='Arena Replay stability test' uv run python -m recorder.benchmark --minutes 4320 --bitrate-mbps 0.5 --job-interval 600 --sample-seconds 15
```

Esse perfil de bitrate baixo é **apenas** um teste prolongado de continuidade de processos/serviços e pedidos sintéticos; não substitui um ensaio prolongado na taxa real, nem testa a rotina diária programada de manutenção. 4 × 0,5 Mbps × 72 h = 64,8 GB brutos, sem TS, cópias/exports e margem. A 4 Mbps/câmera seriam 518,4 GB brutos; não execute isso num disco pequeno. O programa faz uma estimativa de espaço antes de começar, exige 10 GiB livres de reserva por padrão e para se atingir esse limite durante a execução. A verificação é periódica, não uma garantia contra uso de disco por outros programas. Para escolher um disco diferente, use `--output /caminho/de/disco/pasta-de-testes`. Esse local deve ser privado e nunca versionado. Mantenha o computador ligado à energia, ventilado e sem suspensão. Ctrl+C termina os processos de teste; os relatórios e os dados de teste permanecem para análise. Inspecione o caminho antes de apagar exclusivamente uma pasta `run-...` antiga; jamais apague `storage/` inteira.

## Relatórios e interpretação

`summary.json` resume resultados; `metrics.csv` contém amostras temporais de CPU geral, iowait, RAM disponível, espaço livre, crescimento do uso de disco no filesystem, bytes/s no loopback, CPU aproximada de árvores de processos (publicadores, gravador, API e subprocessos FFmpeg) e estados/segmentos por quadra. CPU por grupo é em unidades de **um núcleo lógico**: 100% = um núcleo; o total do host está entre 0–100%. MediaMTX, outros processos e o próprio benchmark entram no total do host, mas não nos três grupos. Amostragem e filhos muito curtos podem distorcer os números por processo. Loopback inclui todo o tráfego local, inclusive downloads; não mede Ethernet/PoE ou upload WAN. O uso de disco também inclui outros processos que escrevam no mesmo filesystem. O tempo de geração de pedido inclui fila/polling; o total inclui download local. Logs por processo ficam na pasta do ensaio. O programa retorna `review_required` se houver falhas, falta de tarefas ou cobertura aproximada dos manifests abaixo de 95%. Isso não é aprovação automática de qualidade, continuidade exata ou capacidade: examine as lacunas/estados e tempos de espera. O teste não testa perda de conexão deliberada (já testada no monitoramento), concorrência massiva, backups/limpeza sob agenda ou reinicialização do sistema operacional. A rotina agendada deverá ser verificada na instalação definitiva.

Metas preliminares para análise, não garantias: quatro quadras gravando após aquecimento, nenhum erro de prévia/pedido, CPU sem saturação sustentada, RAM livre suficiente, iowait sem picos prolongados, espaço livre seguro e tempos de geração aceitáveis. Validar latência e qualidade com a câmera física antes de decidir se o hardware é suficiente. Primeiro medir uma câmera física real (resolução, codec, FPS, GOP, bitrate médio e pico, qualidade noturna), depois quatro no Dell/HD/PoE final com a rede real e as rotinas programadas. Não extrapolar linearmente o processamento de prévias/exports nem considerar aprovação da operação comercial pelo ensaio sintético.

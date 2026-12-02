# Arena Replay — auditoria pré-hardware

## Escopo e decisão

Congelar novas funcionalidades até concluir as verificações. Manter mobile-first e a
política de originais por 7 dias e exportações compradas por 2 horas a partir da
publicação. A inicialização automática, BIOS, montagem de disco, driver de vídeo,
serviços systemd e rede física ficam para o notebook definitivo.

## Verificação local

Da raiz do repositório:

```bash
uv run python -m pytest -q
(cd frontend && npm test && npm run build)
uv run python -m recorder.audit --storage storage
```

O diagnóstico consulta o banco e verifica os checksums e a integridade dos backups.
Não restaura nem apaga arquivos. Pode criar o arquivo cooperativo de lock em um
storage existente. Não executar sobre um disco de produção intensamente ocupado;
a verificação integral do SQLite e dos backups pode gerar I/O. `warn` exige revisão,
`fail` retorna código 1. Um arquivo MP4 não vazio não prova decodificação íntegra.
Não compartilhar relatórios ou logs sem verificar se contêm informações privadas.

## Segurança e confiabilidade: mudanças e limites

- Worker de fulfillment único por raiz de armazenamento; uma segunda instância
  com pagamentos simulados deve falhar antes de recuperar pedidos em processamento.
  O limite de concorrência do vídeo e os tickets continuam locais ao processo.
- Conexões SQLite de runtime usam `mode=rw`: não recriam um banco desaparecido.
  O marcador de restauração bloqueia também instâncias com store em cache.
- O serviço administrativo passa pelo limite de corpo, requisições e concorrência
  já usado pela API. Manter loopback, senha, origem e cookies restritos; não publicar
  o admin em proxy. Não usar `--workers` maior que 1 no serviço atual.
- O protótipo é exclusivamente de teste. `ARENA_PUBLIC_MODE` bloqueia checkout e
  downloads pagos; nunca combinar com pagamento simulado. Não expor endpoints de
  teste à internet. Na implantação revisar HTTPS, firewall, proxy confiável,
  sanitização dos logs de URL (tickets assinados), configuração de CORS/hosts e
  limites por IP, incluindo NAT da arena.
- Backups contêm banco e horários, não os vídeos nem a senha administrativa.
  Manter uma cópia em outro dispositivo. Restaurar somente com os serviços parados.
  O procedimento existente é explícito, não uma recuperação automática sem operador.
- Pedidos pendentes/falhos ainda podem proteger gravações além de 7 dias. Definir
  expiração de pagamento, reconciliação e reembolso antes do Pix real; não apagar
  gravações associadas a pedidos pagos não resolvidos automaticamente.
- A remoção física de exportações expiradas pode atrasar por locks de gravação ou
  transferência; a autorização de novos downloads expira em 2 horas. Sessões
  incompletas ou não reconhecidas são preservadas para análise. Verificar volume
  desses resíduos na operação; não apagar automaticamente sem validar o manifesto.

## Ensaio de recuperação sem tocar no banco real

Os testes de `tests/test_backup.py`, `tests/test_resilience_audit.py`,
`tests/test_fulfillment.py`, `tests/test_purchase_retention.py` e
`tests/test_storage_manager.py` usam diretórios temporários. Exercitam recuperação
lógica, backups corrompidos, exclusão segura, falhas de exportação e proteção de
pedidos. Não equivalem a desligar abruptamente o computador ou perder um HD.

## Portões de aprovação

1. Local: suíte completa, build, diagnóstico, revisão manual do diff e reprodução
   visual em larguras de 320, 360, 390, 430 px; validar teclado, foco, toque, download,
   falha de conexão, carrinho, expiração e mensagens de erro. Não simular pagamento
   real.
2. Notebook: instalar e validar disco, montagem, energia, temperatura, drivers,
   serviços e reinício. Ensaiar falha de rede/energia e recuperação em ambiente de
   piloto. Não tratar benchmark simulado como medição de câmera real.
3. Câmeras: começar com uma câmera real, verificar RTSP, timestamps, qualidade,
   consumo e integridade dos segmentos; expandir para quatro depois de medir.
4. Comercial: homologar Pix e idempotência de webhook, conciliação e estornos,
   internet de saída e concorrência, HTTPS, autorização e privacidade/LGPD; aprovar
   em Android e iPhone reais, inclusive downloads grandes. Só então liberar vendas.

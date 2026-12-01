# API pública — primeira camada de segurança (teste local)

Instalar por cima de Monitoring v0.1, com os serviços parados. Não há novas dependências, alterações de banco ou arquivos de credenciais.

## Desenvolvimento, jornada de compra simulada (somente loopback)

```sh
ARENA_PUBLIC_MODE=0 ARENA_TEST_PAYMENTS=1 uv run python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
```

## Ensaio do modo público (também somente loopback)

```sh
ARENA_PUBLIC_MODE=1 ARENA_TEST_PAYMENTS=0 uv run python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
```

Esse modo permite apenas saúde, quadras, catálogo, cotação e prévias com marca d'água. Não permite criação de pedidos, consulta de pedidos, simulação de pagamento, entrega de pedidos antigos, downloads pagos, documentação OpenAPI ou painel administrativo. A combinação de modo público e pagamentos simulados impede a inicialização. O checkout comercial real ainda não existe. Não publicar na internet.

```sh
curl -i http://127.0.0.1:8000/api/health
curl -i http://127.0.0.1:8000/admin
curl -i http://127.0.0.1:8000/docs
curl -i -X POST http://127.0.0.1:8000/api/courts/court01/orders
```

Esperado: 200, 404, 404, 404. Para testar sobrecarga sem vídeo, com o modo de ensaio aberto e sem outras solicitações de prévia no minuto corrente:

```sh
for i in $(seq 1 7); do curl -s -o /dev/null -w '%{http_code}\n' -H 'Content-Type: application/json' -d '{}' http://127.0.0.1:8000/api/courts/court01/preview; done
```

Esperado: seis 422 (requisição propositalmente inválida) e um 429, salvo cruzamento da janela de 60 segundos. Repetir após a virada se necessário. O painel continua separado na porta 8001.

## Limites provisórios

Por processo, janelas fixas de 60 s: geral 240 por origem / 1200 total; prévias 6 / 24; catálogo e cotação 60 / 240; criação de pedidos e simulação 30 / 120. São contadas tentativas, inclusive inválidas. Concorrência: 32 requisições API, 4 consultas pesadas (inclui geração de prévia), 8 streams de mídia. A geração de prévia mantém seu lock individual já existente. Corpo de POST/PUT/PATCH até 16 KiB, leitura limitada a 10 s, JSON quando há corpo. Cabeçalhos de segurança e proibição de symlinks na entrega de mídia. O limite por origem usa o peer ASGI, não cabeçalhos arbitrários; por trás do Vite todos podem compartilhar a origem. Não usar múltiplos workers nesta etapa. Limites reiniciam com o processo ou mudança de janela e devem ser calibrados nos testes de carga. O proxy definitivo deverá aplicar limites antes de alcançar a aplicação, configurar identidade do cliente de forma confiável e não registrar tokens/URLs assinados. A limitação não é proteção integral contra DDoS.

## Pendências antes de produção

HTTPS, firewall, proxy, isolamento de usuários Linux, rede das câmeras, revisão de privacidade/consentimento, confirmação bancária autenticada e idempotente com banco de produção separado dos dados de teste, validade de pedidos pendentes e de arquivos comprados, orçamento de disco, testes de segurança/carga e estabilidade. Prévia pública com marca d'água continua copiável por captura de tela; não é DRM. Não expor as portas 8000/8001 diretamente à internet. Os comandos com `--no-access-log` evitam registros de URLs assinadas no Uvicorn; implementar posteriormente logs sanitizados de segurança.

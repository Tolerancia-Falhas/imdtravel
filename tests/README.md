# Relatório de implementação e testes do IMDTravel

O IMDTravel coordena a compra de passagens usando AirlinesHub, Exchange e Fidelity. A Parte 1 mede como o sistema se comporta em condições normais e quando uma dependência falha. A execução de referência usa as quatro imagens. A implementação da equipe usa Python, FastAPI e SQLite.

## Etapa 1 — Ambiente de referência

O Docker Compose subiu os quatro serviços no Windows e todos atingiram o estado `healthy`. Executamos `COMPOSE_FILE=docker-compose.hub.yml bash ./testes.sh --com-falhas` no Git Bash. Foram **43 verificações aprovadas e zero falhas**. [Saída do teste](referencia-windows.txt)

| Cenário | Resultado observado |
|---|---|
| Compra válida | HTTP `201`, um assento consumido, bônus creditado e uma venda nova em `/sales`. |
| Compra concorrente | 25 solicitações para 20 assentos retornaram 20 × `201` e 5 × `409`. O estoque chegou a zero e `/sales` ganhou 20 registros. |
| Fidelity indisponível | HTTP `500` após 44 segundos. O AirlinesHub consumiu um assento e `/sales` manteve a mesma quantidade de registros. |

O caso do Fidelity mostra o ponto em que os serviços divergem. O AirlinesHub baixa o estoque em `/sell` antes de o IMDTravel pedir o bônus. Se a entrega do bônus falha nesse intervalo, o cliente recebe erro depois que o assento já foi consumido.

## Etapa 2 — API Python e contrato de compra

A API passou a aceitar `POST /buyTicket` com `flight`, `day` e `user`. Testamos a inicialização no Windows e conferimos a rota em `/docs`. O pedido válido retornou `501`. Sete entradas inválidas retornaram `400`, incluindo campo ausente, texto vazio, datas inválidas e JSON malformado. Também verificamos a leitura dos valores padrão e a substituição das três URLs por variáveis de ambiente. [Como rodar a API](../README.md#rodar-a-api-python-no-windows)

## Etapa 3 — Registro de vendas e saúde

O processo cria a tabela `sales` ao iniciar. O SQLite registra os identificadores de correlação e transação, voo, dia, usuário, valores em centavos e instante em UTC. A variável `SALES_DIR` define o diretório do arquivo, que poderá ser montado no volume nomeado na etapa de integração com Docker.

Os testes abaixo foram executados no Windows com uma instância local do Uvicorn e um banco temporário. As vendas foram gravadas pelo componente de armazenamento da aplicação com dados fictícios. O fluxo de compra da etapa 2 ainda responde `501` para entradas válidas.

| Cenário | Resultado observado |
|---|---|
| Primeira inicialização | O arquivo e a tabela foram criados. `/health` retornou `200` com `status: ok` e `uptimeS` numérico. `/sales` retornou `[]`. |
| 25 gravações concorrentes | `/sales` devolveu as 25 vendas com seus identificadores e valores. A consulta ao banco confirmou a gravação em centavos inteiros. |
| Reinício do Uvicorn | `/sales` voltou com os mesmos 25 registros. |
| Arquivo do banco temporariamente indisponível | `/health` retornou `503` com `status: down`, e `/sales` retornou `503`. Ao recolocar o arquivo original, ambos voltaram a responder `200`. |

Com a API rodando na porta `8000`, estes comandos permitem conferir os dois endpoints no PowerShell:

```powershell
curl.exe -i http://127.0.0.1:8000/health
curl.exe -i http://127.0.0.1:8000/sales
```

## Etapa 9 — Persistência e rastreabilidade

Subimos o sistema do zero com `docker compose down -v` e `docker compose up -d --build --wait`. Seguimos o roteiro "Uma compra, do começo ao fim" do [TESTES.md](https://github.com/gibeonufrn/projeto-tolerancia/blob/main/TESTES.md) e compramos `IMD200` em `2026-12-03` com `X-Correlation-Id: p9-1795467909`. Os logs foram copiados antes de recriar os containers, porque um container novo começa sem o histórico do anterior. [Rastreabilidade](rastreabilidade.txt) · [Persistência](persistencia.txt)

| Cenário | Resultado observado |
|---|---|
| Compra com cid fixo | Os quatro `/health` responderam `ok`. A compra retornou HTTP `201` em 831 ms, com o mesmo cid no cabeçalho. O estoque passou de 20 para 19, a venda apareceu em `/sales` e o Fidelity creditou 445 pontos com esse cid na entrada. |
| Logs filtrados pelo cid | Seis linhas JSON do IMDTravel: `airlineshub.flight` (24 ms), `exchange.convert` (65 ms), `airlineshub.sell` (601 ms), `fidelity.bonus` (112 ms), `sales.record` (22 ms) e `http.request` com status `201` (831 ms). |
| `docker compose restart imdtravel` | O container continuou o mesmo (`4dd7e1b049fe`) e o `uptimeS` voltou a 4. `/sales` manteve o registro, sem diferença em relação ao conteúdo anterior. |
| `docker compose up -d --no-deps --force-recreate --wait imdtravel` | Um container novo (`ddd3cfd904b8`) montou o mesmo volume `imdtravel-python_sales-data` em `/data`. `/sales` continuou igual. |
| `docker compose down` e `docker compose up -d --wait` | Os quatro containers foram removidos e criados de novo. `/sales` manteve a venda do cid, e o estoque de `IMD200` em `2026-12-03` voltou a 20, porque o AirlinesHub recria o catálogo a cada subida. |

O último cenário confirmou o que o arquivo [EXECUCAO.md](https://github.com/gibeonufrn/projeto-tolerancia/blob/main/EXECUCAO.md#3-parar-o-sistema) descreve: estoque, taxa e pontos ficam em memória, e só o registro de vendas sobrevive, porque está no volume nomeado.

As imagens `baseline` do AirlinesHub, do Exchange e do Fidelity só escrevem na saída padrão as mensagens de inicialização do Spring. `baseline` é a única tag publicada no Docker Hub, e a biblioteca comum dessas imagens se descreve como "/health, e depois log, correlação e injeção de falhas". Por isso o filtro pelo cid encontra zero linhas nesses três serviços. A compra pode ser seguida pelos logs do IMDTravel, que registram cada chamada com URL, status e duração, e pelo Fidelity, que guarda o cid em cada entrada de `/points`.

## Etapa 10 — Compra com o Fidelity indisponível

Rodamos `bash ./testes.sh --reiniciar --com-falhas` com a versão Python: **43 verificações aprovadas e zero falhas**. Depois repetimos o roteiro "Uma dependência fora do ar" do [TESTES.md](https://github.com/gibeonufrn/projeto-tolerancia/blob/main/TESTES.md), com `X-Correlation-Id: p10-1795477857`. Assim medimos o tempo com o `curl` e seguimos a compra nos logs. [Saída do testes.sh](imdtravel-python-com-falhas.txt) · [Roteiro manual, logs e conciliação](fidelity-indisponivel.txt)

| Medida | `testes.sh`, seção 7 | Roteiro manual |
|---|---|---|
| Par | `IMD100` em `2026-12-01` | `IMD200` em `2026-12-01` |
| cid | `074bfa4b-7f4d-4151-b10a-c49b518529f9`, gerado pelo IMDTravel | `p10-1795477857` |
| Status HTTP | `500` | `500` com `{"error":"internal-error"}` |
| Tempo de resposta | 6 s no script, 4,82 s no log | 4,97 s no `curl`, 4,73 s no log |
| Chamada `/bonus` | `ConnectionError` após 3,99 s | `ConnectionError` após 3,99 s |
| Estoque | um assento consumido | de 20 para 19 |
| `/sales` | nenhuma linha nova | 22 antes e depois, nenhuma linha com o cid |
| Fidelity depois do teste | voltou a `healthy` | voltou a `healthy`, `/health` com `status: ok` |

Nos logs, a compra manual passa por `airlineshub.flight`, `exchange.convert` e `airlineshub.sell`, que retornou `201` em 722 ms. Ela falha em `fidelity.bonus`. As linhas `fidelity.bonus` e `http.request` registram o erro com o cid da compra. O detalhe da exceção é `NameResolutionError`: com o container parado, o nome `fidelity` deixa de existir no DNS da rede do Docker. O Requests não tem timeout por padrão (`timeout=None`) e não repete a chamada (`max_retries=0`). A mensagem "Max retries exceeded" é o texto padrão do urllib3, mesmo sem nenhuma nova tentativa. Os quase 4 s medidos são o tempo até a resolução do nome falhar, e não um limite configurado pelo grupo. 

Ao final, fizemos a comparação para cada par do catálogo, com o estoque descontado no AirlinesHub (`20 − seatsAvailable`) e as linhas de `/sales`:

| Par | Descontado no AirlinesHub | Vendas em `/sales` |
|---|---|---|
| `IMD100` em `2026-12-01` | 3 | 2 |
| `IMD100` em `2026-12-02` | 20 | 20 |
| `IMD200` em `2026-12-01` | 1 | 0 |
| **Total** | **24** | **22** |

A diferença de dois assentos corresponde às duas compras que falharam no `/bonus`. Nos dois casos, o `/sell` vendeu o assento, o IMDTravel não gravou a venda e o cliente recebeu `500`. Nada devolve esse assento ao estoque. É a janela irreversível da figura `p1-janela-irreversivel.png`, no caso "O Fidelity está fora do ar".

## Etapa 11 — Falhas depois da baixa do assento

A figura [`p1-janela-irreversivel.png`](https://github.com/gibeonufrn/projeto-tolerancia/blob/main/docs/figuras/p1-janela-irreversivel.png) mostra três casos em que o assento já saiu do estoque e a compra não termina. O caso "O Fidelity está fora do ar" foi medido na [etapa 10](#etapa-10--compra-com-o-fidelity-indisponível). 

### O IMDTravel morre depois do `/sell`

Reproduzimos o caso com uma queda real do IMDTravel, usando `docker compose kill` (SIGKILL). Para ter tempo de matar o processo logo depois do `/sell`, paramos o Fidelity antes da compra. Assim, depois do `201` do `/sell`, o IMDTravel fica cerca de 4 s tentando resolver o nome `fidelity`, como medido na etapa 10. Esse recurso só segura a janela, e nenhuma requisição chegou ao Fidelity. Assim que o log mostrou o `airlineshub.sell` da compra, matamos o container. A compra foi de `IMD300` em `2026-12-01`, com `X-Correlation-Id: p11-1795479199`. [Comandos e saídas](falha-imdtravel-apos-sell.txt)

| Verificação | Resultado observado |
|---|---|
| Resposta ao cliente | Nenhuma. O `curl` terminou com código `000` após 2,15 s e saída `52` ("Empty reply from server"). |
| Container do IMDTravel | `Exited (137)`, encerrado por SIGKILL. |
| Log da compra | Só `airlineshub.flight`, `exchange.convert` e `airlineshub.sell` com status `201` (669 ms). Não há `fidelity.bonus`, `sales.record` nem `http.request`. |
| Estoque de `IMD300` em `2026-12-01` | De 20 para 19. |
| `/sales` | 22 registros antes e depois, nenhum com o cid da compra. |
| Depois de reiniciar o IMDTravel e o Fidelity | O estoque continua em 19 e `/sales` continua sem a venda. Nada é recuperado. |

O `transactionId` devolvido pelo `/sell` só existia na memória do processo que morreu. O log registra o status do `/sell`, mas não o identificador da transação. O assento foi consumido, o cliente não recebeu nada e o IMDTravel não guarda nenhum registro da venda. O estoque fica permanentemente menor.

### O `/sell` responde 500 depois de vender

Não conseguimos reproduzir esse caso na Parte 1. Nas imagens desta parte, o AirlinesHub sempre responde o `/sell` normalmente. A falha em que ele vende o assento e não devolve a resposta só existe na [injeção de falhas](https://github.com/gibeonufrn/projeto-tolerancia/blob/main/FALHAS.md) da Parte 2. Por isso, analisamos pelo nosso código o que aconteceria.

Na compra, o IMDTravel chama o `/sell` e confere a resposta ([`main.py:261`](../imdtravel/main.py#L261)). Se o AirlinesHub responder com erro, ou fechar a conexão sem responder, o IMDTravel para a compra ali e devolve `500` para o cliente ([`main.py:121`](../imdtravel/main.py#L121)). A venda não é salva em `/sales` e o bônus não é pedido.

O problema é que o AirlinesHub já tinha tirado o assento do estoque. O cliente recebe erro, mas o assento foi vendido mesmo assim. Se ele tentar comprar de novo, o IMDTravel faz outro `/sell` e outro assento é vendido, porque o AirlinesHub não tem como saber que é a mesma compra. No fim, o cliente pagaria duas vezes por uma viagem só.

# Relatório de testes da Parte 1

Aqui estão os testes que fizemos durante a Parte 1, enquanto implementávamos o IMDTravel em Python, com FastAPI e SQLite. O objetivo era ver como o sistema se comporta normalmente e quando uma dependência falha.

## API e contrato de compra

A API passou a aceitar `POST /buyTicket` com `flight`, `day` e `user`. Testamos a inicialização no Windows e conferimos a rota em `/docs`. Nessa fase o fluxo de compra ainda não existia, então o pedido válido respondia `501`. Sete entradas inválidas responderam `400`, entre elas campo faltando, texto vazio, datas inválidas e JSON malformado. Também conferimos os valores padrão e a troca das três URLs por variáveis de ambiente. [Como subir](../README.md#como-subir)

## Registro de vendas e `/health`

O IMDTravel cria a tabela `sales` quando inicia. Cada venda guarda o id de correlação, o id da transação, voo, dia, usuário, valores em centavos e o instante em UTC. A variável `SALES_DIR` define a pasta do arquivo, que depois foi montada no volume `sales-data`.

Rodamos estes testes no Windows, com o Uvicorn local e um banco temporário. As vendas foram gravadas direto pelo componente de armazenamento, com dados de teste, porque a compra ainda respondia `501`.

| Cenário | O que aconteceu |
|---|---|
| Primeira inicialização | O arquivo e a tabela foram criados. O `/health` respondeu `200` com `status: ok` e `uptimeS`, e o `/sales` respondeu `[]`. |
| 25 gravações ao mesmo tempo | O `/sales` trouxe as 25 vendas com os ids e valores certos. Conferindo no banco, os valores estavam em centavos inteiros. |
| Reinício do Uvicorn | O `/sales` voltou com os mesmos 25 registros. |
| Arquivo do banco indisponível por um tempo | O `/health` respondeu `503` com `status: down`, e o `/sales` também respondeu `503`. Quando colocamos o arquivo de volta, os dois voltaram a responder `200`. |

Com a API rodando na porta `8000`, dá para conferir os dois endpoints no PowerShell:

```powershell
curl.exe -i http://127.0.0.1:8000/health
curl.exe -i http://127.0.0.1:8000/sales
```

## Persistência e rastreabilidade

Subimos o sistema do zero com `docker compose down -v` e `docker compose up -d --build --wait`. Depois compramos o `IMD200` em `2026-12-03` com `X-Correlation-Id: p9-1795467909` e acompanhamos a compra do começo ao fim. Copiamos os logs antes de recriar os containers, porque um container novo começa sem o histórico do anterior. Saídas: [rastreabilidade](rastreabilidade.txt) e [persistência](persistencia.txt).

| Cenário | O que aconteceu |
|---|---|
| Compra com cid fixo | Os quatro `/health` responderam `ok`. A compra respondeu `201` em 831 ms, com o mesmo cid no cabeçalho. O estoque foi de 20 para 19, a venda apareceu no `/sales` e o Fidelity creditou 445 pontos com esse cid na entrada. |
| Logs filtrados pelo cid | Seis linhas JSON do IMDTravel: `airlineshub.flight` (24 ms), `exchange.convert` (65 ms), `airlineshub.sell` (601 ms), `fidelity.bonus` (112 ms), `sales.record` (22 ms) e `http.request` com status `201` (831 ms). |
| `docker compose restart imdtravel` | O container continuou o mesmo (`4dd7e1b049fe`) e o `uptimeS` voltou para 4. O `/sales` manteve o registro, sem nenhuma diferença. |
| `docker compose up -d --no-deps --force-recreate --wait imdtravel` | Um container novo (`ddd3cfd904b8`) montou o mesmo volume `imdtravel-python_sales-data` em `/data`, e o `/sales` continuou igual. |
| `docker compose down` e `docker compose up -d --wait` | Os quatro containers foram removidos e criados de novo. O `/sales` manteve a venda do cid, e o estoque do `IMD200` em `2026-12-03` voltou para 20, porque o AirlinesHub recria o catálogo toda vez que sobe. |

O último caso mostra que o estoque, a taxa e os pontos ficam só na memória das dependências. O registro de vendas é o único que sobrevive, porque está no volume.

Nas imagens `baseline`, o AirlinesHub, o Exchange e o Fidelity só escrevem na saída padrão as mensagens de inicialização do Spring, sem log das requisições. Por isso, filtrando pelo cid, não aparece nenhuma linha desses três serviços. A compra pode ser seguida pelos logs do IMDTravel, que registram cada chamada com URL, status e duração, e pelo Fidelity, que guarda o cid em cada entrada do `/points`.

## Compra com o Fidelity fora do ar

Rodamos `bash ./testes.sh --reiniciar --com-falhas` com a nossa versão: **43 verificações aprovadas e nenhuma falha**. Depois fizemos uma compra à mão com o Fidelity parado, usando `X-Correlation-Id: p10-1795477857`, para medir o tempo com o `curl` e seguir a compra nos logs. Saídas: [testes.sh](imdtravel-python-com-falhas.txt) e [roteiro manual, logs e conferência](fidelity-indisponivel.txt).

| Medida | `testes.sh`, seção 7 | Roteiro manual |
|---|---|---|
| Par | `IMD100` em `2026-12-01` | `IMD200` em `2026-12-01` |
| cid | `074bfa4b-7f4d-4151-b10a-c49b518529f9`, gerado pelo IMDTravel | `p10-1795477857` |
| Status HTTP | `500` | `500` com `{"error":"internal-error"}` |
| Tempo de resposta | 6 s no script, 4,82 s no log | 4,97 s no `curl`, 4,73 s no log |
| Chamada `/bonus` | `ConnectionError` depois de 3,99 s | `ConnectionError` depois de 3,99 s |
| Estoque | um assento consumido | de 20 para 19 |
| `/sales` | nenhuma linha nova | 22 antes e depois, nenhuma com o cid |
| Fidelity depois do teste | voltou a `healthy` | voltou a `healthy`, com `/health` em `status: ok` |

Nos logs, a compra manual passa por `airlineshub.flight`, `exchange.convert` e `airlineshub.sell`, que respondeu `201` em 722 ms, e falha em `fidelity.bonus`. As linhas `fidelity.bonus` e `http.request` registram o erro com o cid da compra. A exceção é `NameResolutionError`: com o container parado, o nome `fidelity` some do DNS da rede do Docker. O Requests não tem timeout por padrão (`timeout=None`) e não repete a chamada (`max_retries=0`). A mensagem "Max retries exceeded" é só o texto padrão do urllib3, mesmo sem nenhuma nova tentativa. Os quase 4 s medidos são o tempo até a resolução do nome falhar, e não um limite que nós configuramos.

No fim, comparamos para cada par do catálogo o estoque descontado no AirlinesHub (`20 − seatsAvailable`) com as linhas do `/sales`:

| Par | Descontado no AirlinesHub | Vendas no `/sales` |
|---|---|---|
| `IMD100` em `2026-12-01` | 3 | 2 |
| `IMD100` em `2026-12-02` | 20 | 20 |
| `IMD200` em `2026-12-01` | 1 | 0 |
| **Total** | **24** | **22** |

Os dois assentos de diferença são das duas compras que falharam no `/bonus`. Nos dois casos o `/sell` vendeu o assento, o IMDTravel não gravou a venda e o cliente recebeu `500`. Nada devolve esse assento ao estoque.

## Falhas depois da baixa do assento

Há três casos em que o assento já saiu do estoque e a compra não termina: o Fidelity fora do ar, o IMDTravel morrendo depois do `/sell` e o `/sell` respondendo erro depois de vender. O primeiro foi medido na [seção anterior](#compra-com-o-fidelity-fora-do-ar).

### O IMDTravel morre depois do `/sell`

Reproduzimos esse caso derrubando de verdade o IMDTravel com `docker compose kill` (SIGKILL). Para dar tempo de matar o processo logo depois do `/sell`, paramos o Fidelity antes da compra. Assim, depois do `201` do `/sell`, o IMDTravel fica uns 4 s tentando resolver o nome `fidelity`, como vimos na seção anterior. Isso só serve para segurar a janela, e nenhuma requisição chegou ao Fidelity. Assim que o log mostrou o `airlineshub.sell` da compra, matamos o container. A compra foi do `IMD300` em `2026-12-01`, com `X-Correlation-Id: p11-1795479199`. [Comandos e saídas](falha-imdtravel-apos-sell.txt)

| Verificação | O que aconteceu |
|---|---|
| Resposta ao cliente | Nenhuma. O `curl` terminou com código `000` depois de 2,15 s e saída `52` ("Empty reply from server"). |
| Container do IMDTravel | `Exited (137)`, encerrado por SIGKILL. |
| Log da compra | Só `airlineshub.flight`, `exchange.convert` e `airlineshub.sell` com status `201` (669 ms). Não tem `fidelity.bonus`, `sales.record` nem `http.request`. |
| Estoque do `IMD300` em `2026-12-01` | De 20 para 19. |
| `/sales` | 22 registros antes e depois, nenhum com o cid da compra. |
| Depois de reiniciar o IMDTravel e o Fidelity | O estoque continua em 19 e o `/sales` continua sem a venda. Nada é recuperado. |

O `transactionId` devolvido pelo `/sell` só existia na memória do processo que morreu. O log registra o status do `/sell`, mas não o id da transação. O assento foi consumido, o cliente não recebeu nada e o IMDTravel não tem nenhum registro da venda, então o estoque fica menor para sempre.

### O `/sell` responde 500 depois de vender

Não conseguimos reproduzir esse caso na Parte 1, porque nas imagens dessa parte o AirlinesHub sempre responde o `/sell` normalmente. A falha em que ele vende o assento e não devolve a resposta só aparece com a injeção de falhas da Parte 2. Por isso, analisamos pelo código o que aconteceria.

Na compra, o IMDTravel chama o `/sell` e confere a resposta ([`main.py:261` na BASELINE](https://github.com/Tolerancia-Falhas/imdtravel/blob/BASELINE/imdtravel/main.py#L261)). Se o AirlinesHub responder com erro, ou fechar a conexão sem responder, a compra para ali e o cliente recebe `500` ([`main.py:121` na BASELINE](https://github.com/Tolerancia-Falhas/imdtravel/blob/BASELINE/imdtravel/main.py#L121)). A venda não é salva no `/sales` e o bônus não é pedido.

O problema é que o AirlinesHub já tirou o assento do estoque. O cliente recebe erro, mas o assento foi vendido mesmo assim. Se ele tentar comprar de novo, o IMDTravel faz outro `/sell` e mais um assento é vendido, porque o AirlinesHub não tem como saber que é a mesma compra. No fim, o cliente pagaria duas vezes pela mesma viagem.

Na Parte 2 conseguimos medir esse caso com a falha de omissão: na BASELINE, as cinco compras do cenário `omissao` consumiram cinco assentos e responderam `500`, sem nenhuma venda gravada ([medições](parte2/antes/README.md)).

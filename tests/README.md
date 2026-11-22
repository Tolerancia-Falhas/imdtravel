# Relatório de implementação e testes do IMDTravel

O IMDTravel coordena a compra de passagens usando AirlinesHub, Exchange e Fidelity. A Parte 1 mede como o sistema se comporta em condições normais e quando uma dependência falha. A execução de referência usa as quatro imagens do professor. A implementação da equipe usa Python, FastAPI e SQLite.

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

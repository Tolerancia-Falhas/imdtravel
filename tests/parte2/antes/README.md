# Parte 2 · Medições da BASELINE

Executamos os cenários em 29/11/2026, no Windows com Docker Desktop e Git Bash. O código Python e as dependências da aplicação correspondem à tag `BASELINE` (`7e5089e`). O ambiente da etapa 1 (`7c41a6c`) usa as imagens `:parte2` do professor para injetar as falhas.

Cada cenário disparou cinco compras para o mesmo voo (`IMD200`, dia `2026-12-05`) e para um usuário próprio, com intervalo configurado de um segundo entre os disparos. O script recria as dependências e começa cada cenário com 20 assentos. Usamos um projeto Compose separado, com seu próprio volume SQLite, na porta `8082`.

## Resultados observados

Os tempos da tabela são as durações medidas pelo `curl` no cliente, arredondadas para duas casas decimais. Os arquivos de saída preservam os valores por compra e os eventos correlacionados.

| Cenário | Probabilidade | Duração da falha | Respostas HTTP | Menor–maior duração | Assentos consumidos | Vendas em `/sales` | Bônus em `/points` |
|---|---:|---:|---|---:|---:|---:|---:|
| [Normal](normal.txt) | 0 | 0 s | 5 × `201` | 0,85–1,08 s | 5 | 5 | 5 |
| [Tempo](tempo.txt) | 1 | 3 s | 5 × `201` | 1,52–4,19 s | 5 | 5 | 5 |
| [Resposta](resposta.txt) | 1 | 0 s | 3 × `201`, 2 × `500` | 0,23–1,11 s | 4 | 3 | 4 |
| [Omissão](omissao.txt) | 1 | 5 s | 5 × `500` | 1,94–54,82 s | 5 | 0 | 0 |
| [Crash](crash.txt) | 1 | 10 s | 5 × `500` | 0,66–1,12 s | 5 | 0 | 0 |

- **Tempo.** A consulta lenta elevou a maior duração observada de 1,08 s para 4,19 s. As cinco vendas e os cinco bônus chegaram.
- **Resposta.** Três vendas foram confirmadas e gravadas com taxa fora da faixa, duas com taxa zero e uma com taxa `54838000`. A taxa negativa gerou `500` na validação do registro da venda, após o consumo de um assento e o crédito do bônus. A taxa não numérica gerou `500` na conversão, antes do `/sell`.
- **Omissão.** O AirlinesHub consumiu os cinco assentos e omitiu as confirmações. A primeira compra durou 54,82 s na medição do cliente. No log do IMDTravel, a mesma compra levou 5.066 ms, dos quais 5.004 ms foram na chamada ao `/sell`. A origem da diferença entre as duas medições não foi determinada.
- **Crash.** A queda do Fidelity fez as cinco compras retornarem erro depois de consumir os assentos. Após a recuperação, a consulta ao Fidelity encontrou zero bônus para o usuário do cenário.

## Reprodução

No Git Bash, a partir do commit da etapa 1, com Docker, `curl` e `jq` disponíveis:

```bash
export COMPOSE_PROJECT_NAME=imdtravel-baseline-cenarios
export IMDTRAVEL_HOST_PORT=8082
export IMAGE_TAG=parte2
export INTERVALO=1
export MANTER=0
docker compose up -d --build --wait
bash ./cenario.sh normal 0 0 5
bash ./cenario.sh tempo 1 3 5
bash ./cenario.sh resposta 1 0 5
bash ./cenario.sh omissao 1 5 5
bash ./cenario.sh crash 1 10 5
docker compose down
```

Os argumentos após o nome do cenário são a probabilidade da falha, a duração da janela em segundos e o número de compras. O cenário `resposta` sorteia a variante da taxa inválida a cada requisição. Para comparar com a versão final, use os mesmos argumentos e registre as variantes que aparecerem nos logs.

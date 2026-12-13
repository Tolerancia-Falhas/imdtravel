# Execução oficial da BASELINE

Executamos a tag `BASELINE` (`7e5089e`) em 07/12/2026, na [mesma máquina do piloto](../piloto/README.md), com dependências `:parte2` e as quatro falhas do [perfil compartilhado](../falhas-juntas.json). O ambiente começou com `/sales` vazio e 20 assentos configurados para cada um dos 21 pares voo/dia. A carga fez **120 compras**, com concorrência **4** e espera de **30 s** no cliente. Após a última resposta, aguardamos 30 s antes de coletar os logs e consultar o estado final.

| Medida | BASELINE |
|---|---:|
| Compras tentadas | 120 |
| Compras confirmadas com `201` | 5 |
| Respostas `500` | 115 |
| Tentativas sem resposta | 0 |
| Duração média no cliente | 3.516,782 ms |
| Duração p95 no cliente | 6.031,355 ms |
| Duração máxima no cliente | 6.052,348 ms |
| Compras acima de 5.000 ms | 41 |
| Vendas gravadas em `/sales` com valor fora da faixa | 0 |
| Assentos consumidos | 114 |
| Assentos consumidos sem registro em `/sales` | 109 |
| Bônus devidos por assento consumido | 114 |
| Bônus creditados em `/points` | 6 |

O p95 corresponde à posição `ceil(0,95 × N)` das durações em ordem crescente. Para avaliar os valores em `/sales`, comparamos cada valor em reais com os limites calculados a partir do valor em dólares e da faixa de câmbio do Exchange, com arredondamento para centavos. O balanço de assentos conciliou o estoque final e os eventos de venda do AirlinesHub por voo e dia. Foram 55 confirmações `201` enviadas pelo AirlinesHub e 59 confirmações `201` omitidas.

Os logs confirmaram **91 compras com atraso**, **31 com taxa corrompida**, **59 com omissão** e **10 com disparo de crash**. No `cid=parte3-45d633090fd3-0003`, o Exchange devolveu `NaN`, o AirlinesHub vendeu o assento e o Fidelity creditou o bônus. A validação do valor da venda falhou depois dessas duas operações, e o IMDTravel respondeu `500` sem registrar a venda.

## Arquivos

- [Respostas das 120 compras](compras.jsonl)
- [Logs dos quatro serviços](compras.logs.txt)
- [Contagens e exemplos dos eventos de falha](compras.falhas.json)
- [Estado final de vendas, estoque por par voo/dia e pontos por usuário](compras.estado.json)
- [Métricas calculadas](compras.metricas.json)

## Reprodução

```text
python evidencias/ambiente.py subir BASELINE --falhas
python evidencias/compras.py BASELINE --compras 120 --concorrencia 4 --timeout 30 --saida nova-execucao/baseline/compras.jsonl
python -c "import time; time.sleep(30)"
python evidencias/conferir_falhas.py BASELINE nova-execucao/baseline/compras.jsonl
python evidencias/medir.py BASELINE nova-execucao/baseline/compras.jsonl
python evidencias/ambiente.py parar BASELINE
```

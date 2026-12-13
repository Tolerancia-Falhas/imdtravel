# Execução oficial da FAULT-TOLERANT

Executamos a tag `FAULT-TOLERANT` (`a432763`) em 07/12/2026, na [mesma máquina da BASELINE](../baseline/README.md), com três dependências `:parte2` e o mesmo [perfil de falhas simultâneas](../falhas-juntas.json). Conferimos os parâmetros lidos dos containers e a sequência de pedidos contra a execução da `BASELINE`. Foram **120 compras**, com concorrência **4**, espera de **30 s** no cliente, histórico vazio e 20 assentos iniciais em cada par voo/dia. Após a última resposta, aguardamos 30 s antes de coletar os logs e consultar o estado final.

| Medida | FAULT-TOLERANT |
|---|---:|
| Compras tentadas | 120 |
| Compras confirmadas com `201` | 6 |
| Respostas `200` com venda incerta | 4 |
| Respostas `500` | 110 |
| Tentativas sem resposta | 0 |
| Duração média no cliente | 327,430 ms |
| Duração p95 no cliente | 2.026,532 ms |
| Duração máxima no cliente | 4.521,601 ms |
| Compras acima de 5.000 ms | 0 |
| Vendas gravadas em `/sales` com valor fora da faixa | 0 |
| Assentos consumidos | 10 |
| Assentos consumidos sem registro em `/sales` | 4 |
| Bônus devidos por assento consumido | 10 |
| Bônus creditados em `/points` | 6 |

O estoque final foi conciliado com os eventos do AirlinesHub em todos os 21 pares voo/dia. As quatro vendas sem registro correspondem a confirmações omitidas. Das seis vendas confirmadas, todas tiveram exatamente um bônus observado em `/points`. Cinco créditos já tinham ocorrido no horário da última resposta de compra registrada no log. O sexto ocorreu durante a observação posterior.

Os logs confirmaram **12 compras com atraso**, **22 com taxa corrompida**, **4 com omissão** e **3 janelas de crash**. As três janelas do Fidelity pertencem ao mesmo `cid=parte3-7c136ad8b488-0003`, em tentativas sucessivas de entregar o bônus. O disjuntor de `/sell` recusou 110 chamadas.

## Arquivos

- [Respostas das 120 compras](compras.jsonl)
- [Logs dos quatro serviços](compras.logs.txt)
- [Contagens e exemplos dos eventos de falha](compras.falhas.json)
- [Estado final de vendas, estoque por par voo/dia e pontos por usuário](compras.estado.json)
- [Métricas calculadas](compras.metricas.json)

## Reprodução

```text
python evidencias/ambiente.py subir FAULT-TOLERANT --falhas
python evidencias/compras.py FAULT-TOLERANT --compras 120 --concorrencia 4 --timeout 30 --saida nova-execucao/fault-tolerant/compras.jsonl
python -c "import time; time.sleep(30)"
python evidencias/conferir_falhas.py FAULT-TOLERANT nova-execucao/fault-tolerant/compras.jsonl
python evidencias/medir.py FAULT-TOLERANT nova-execucao/fault-tolerant/compras.jsonl
python evidencias/ambiente.py parar FAULT-TOLERANT
```

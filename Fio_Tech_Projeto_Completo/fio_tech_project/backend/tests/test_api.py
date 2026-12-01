"""Testes isolados: cada execução recebe um SQLite temporário e JSONs originais."""
import importlib, os
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

@pytest.fixture
def client(tmp_path,monkeypatch):
 monkeypatch.setenv('FIO_DB_PATH',str(tmp_path/'test.sqlite'))
 import main
 importlib.reload(main)
 with TestClient(main.app) as app:
  yield app

def test_arquivos_e_consistencia(client):
 r=client.get('/api/dados'); assert r.status_code==200
 d=r.json()
 assert {x for x in d}=={'produtos','materiais','estrutura_produtos','estoque','recursos','pedidos','ordens_producao'}
 assert (len(d['produtos']),len(d['materiais']),len(d['pedidos']),len(d['ordens_producao']))==(4,14,8,5)
 assert client.get('/api/saude').json()['status']=='ok'

def test_calculo_moletom(client):
 rows={x['material']:x for x in client.get('/api/necessidades/PED-0002').json()['materiais']}
 assert rows['M002']['necessario']==210.6
 assert rows['M002']['livre']==130
 assert rows['M002']['falta']==80.6
 assert rows['M009']['falta']==80
 assert rows['M003']['necessario']==31.5
 assert rows['M002']['prazo_reposicao_dias']==10

def test_atendivel_e_recurso_em_manutencao(client):
 rows=client.get('/api/necessidades/PED-0001').json()['materiais']
 assert all(x['falta']==0 for x in rows)
 alerts=client.get('/api/alertas').json()
 assert any('R04' in s for s in alerts['OP-0003'])
 assert any('prazo' in s.lower() for s in alerts['OP-0004'])

def test_edicao_e_persistencia(client):
 resp=client.patch('/api/ordens/OP-0004',json={'data_fim_prevista':'2026-11-24','prioridade':'normal'})
 assert resp.status_code==200,resp.text
 assert client.get('/api/alertas').json()['OP-0004']==[]
 assert next(o for o in client.get('/api/dados').json()['ordens_producao'] if o['numero']=='OP-0004')['data_fim_prevista']=='2026-11-24'

def test_validacao_datas(client):
 assert client.patch('/api/ordens/OP-0004',json={'data_fim_prevista':'2026-11-01'}).status_code==422
 assert client.patch('/api/estoque/M009',json={'quantidade_disponivel':20,'quantidade_reservada':30,'estoque_minimo':500}).status_code==422

def test_filtro_restricao_e_criacao(client):
 payload={'pedido':'PED-0002','produto':'P002','quantidade_planejada':300,'data_inicio_prevista':'2026-11-16','data_fim_prevista':'2026-11-24','prioridade':'alta'}
 assert client.post('/api/ordens',json=payload).status_code==409
 response=client.post('/api/ordens',json={**payload,'confirmar_restricoes':True})
 assert response.status_code==200,response.text
 assert response.json()['numero']=='OP-0006'
 assert len(client.get('/api/dados').json()['ordens_producao'])==6

def test_alterar_sequencia(client):
 before={o['numero']:o['sequencia_programacao'] for o in client.get('/api/dados').json()['ordens_producao']}
 assert client.post('/api/ordens/OP-0004/mover',json={'direcao':-1}).status_code==200
 after={o['numero']:o['sequencia_programacao'] for o in client.get('/api/dados').json()['ordens_producao']}
 assert after['OP-0004']==before['OP-0001'] and after['OP-0001']==before['OP-0004']

def test_progresso_e_recursos(client):
 assert client.post('/api/ordens/OP-0004/progresso',json={'quantidade_produzida':100,'status':'em_producao'}).status_code==200
 assert client.patch('/api/recursos/R04',json={'status':'disponivel'}).status_code==200
 assert not any('R04' in s for s in client.get('/api/alertas').json()['OP-0003'])
 assert client.patch('/api/estoque/M009',json={'quantidade_disponivel':900,'quantidade_reservada':0,'estoque_minimo':500}).status_code==200
 rows={r['material']:r for r in client.get('/api/necessidades/PED-0002').json()['materiais']}
 assert rows['M009']['falta']==0

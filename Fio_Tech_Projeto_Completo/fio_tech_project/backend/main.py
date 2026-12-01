"""Fio Tech – API FastAPI, regras de PCP e persistência SQLite."""
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import json, os, re
from typing import Any
from fastapi import FastAPI, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, String, JSON, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, Session, sessionmaker

BASE=Path(__file__).resolve().parent
DB_PATH=Path(os.environ.get('FIO_DB_PATH',str(BASE/'fio_tech.sqlite3')))
DATA_DIR=Path(os.environ.get('FIO_DATA_DIR',str(BASE/'data')))
engine=create_engine(f'sqlite:///{DB_PATH}',connect_args={'check_same_thread':False})
SessionLocal=sessionmaker(engine,expire_on_commit=False)
SOURCES={'produtos':'codigo','materiais':'codigo','estrutura_produtos':'produto','estoque':'material','recursos':'codigo','pedidos':'numero','ordens_producao':'numero'}
class Base(DeclarativeBase): pass
class Record(Base):
 __tablename__='records'
 key:Mapped[str]=mapped_column(String,primary_key=True)
 kind:Mapped[str]=mapped_column(String,index=True)
 data:Mapped[dict]=mapped_column(JSON,nullable=False)

def load_seed(db:Session):
 if db.scalar(select(Record.key).limit(1)): return
 for kind,keyfield in SOURCES.items():
  path=DATA_DIR/f'{kind}.json'
  if not path.exists():raise RuntimeError(f'JSON obrigatório ausente: {path}')
  objs=json.loads(path.read_text(encoding='utf-8'))
  if not isinstance(objs,list):raise RuntimeError(f'{path.name} deve conter um array')
  for row in objs:
   key=row[keyfield];db.add(Record(key=f'{kind}:{key}',kind=kind,data=row))
 db.commit()

def collect(db:Session)->dict[str,list[dict]]:
 ret={name:[] for name in SOURCES}
 for rec in db.scalars(select(Record)):
  ret[rec.kind].append(dict(rec.data))
 return ret

def find(db:Session,kind:str,key:str)->Record:
 item=db.get(Record,f'{kind}:{key}')
 if not item:raise HTTPException(404,f'{kind} {key} não encontrado')
 return item

def store(db:Session,rec:Record,data:dict):
 rec.data=data;db.add(rec);db.commit()

def inventory_rows(data,product,qty):
 prod=next((p for p in data['produtos'] if p['codigo']==product),None)
 if not prod:raise HTTPException(404,'Produto não encontrado')
 structure=next((s for s in data['estrutura_produtos'] if s['produto']==product),None)
 if not structure:raise HTTPException(422,'Produto sem estrutura')
 mats={m['codigo']:m for m in data['materiais']}
 stocks={s['material']:s for s in data['estoque']}
 rows=[]
 for c in structure['componentes']:
  m=mats[c['material']];stock=stocks[c['material']]
  need=float(Decimal(str(qty))*Decimal(str(c['quantidade']))*(Decimal(1)+Decimal(str(c.get('perda_percentual') or 0))/Decimal(100)))
  need=float(Decimal(str(need)).quantize(Decimal('0.001'),rounding=ROUND_HALF_UP))
  free=round(stock['quantidade_disponivel']-stock['quantidade_reservada'],3)
  lack=round(max(0,need-free),3)
  rows.append(dict(material=m['codigo'],descricao=m['descricao'],unidade=m['unidade_medida'],por_unidade=c['quantidade'],perda_percentual=c.get('perda_percentual') or 0,necessario=need,disponivel=stock['quantidade_disponivel'],reservado=stock['quantidade_reservada'],livre=free,falta=lack,situacao='FALTA' if lack>0 else 'OK',prazo_reposicao_dias=m['prazo_reposicao_dias']))
 return rows

def resources_for(data,product):
 p=next(p for p in data['produtos'] if p['codigo']==product)
 rm={r['codigo']:r for r in data['recursos']}
 return [dict(**rm[x['recurso']],sequencia=x['sequencia'],tempo_unitario_min=x['tempo_unitario_min']) for x in sorted(p['roteiro'],key=lambda x:x['sequencia'])]

def order_alerts(data,order):
 alerts=[]
 if order['pedido']:
  ped=next((p for p in data['pedidos'] if p['numero']==order['pedido']),None)
  if ped and order['data_fim_prevista']>ped['data_entrega']:alerts.append('Previsão após o prazo de entrega')
 resource_map={r['codigo']:r for r in data['recursos']}
 resource_codes=order.get('recursos_programados') or [r['codigo'] for r in resources_for(data,order['produto'])]
 for code in resource_codes:
  r=resource_map.get(code)
  if r and r['status']!='disponivel':alerts.append(f"Recurso {r['codigo']} {r['status']}")
 return alerts

def validate_seed(data):
 codes={k:set(r[SOURCES[k]] for r in rows) for k,rows in data.items()}
 for k,rows in data.items():
  if len(codes[k])!=len(rows):raise ValueError(f'Códigos duplicados em {k}')
 for prod in data['produtos']:
  for step in prod['roteiro']:
   if step['recurso'] not in codes['recursos']:raise ValueError('Recurso inexistente')
 for e in data['estrutura_produtos']:
  if e['produto'] not in codes['produtos']:raise ValueError('Estrutura sem produto')
  for c in e['componentes']:
   if c['material'] not in codes['materiais']:raise ValueError('Estrutura sem material')
 for e in data['estoque']:
  if e['material'] not in codes['materiais'] or e['quantidade_reservada']>e['quantidade_disponivel']:raise ValueError('Estoque inválido')
 if {e['produto'] for e in data['estrutura_produtos']}!=codes['produtos']:raise ValueError('Falta estrutura')
 if {e['material'] for e in data['estoque']}!=codes['materiais']:raise ValueError('Falta estoque')
 for op in data['ordens_producao']:
  if op['produto'] not in codes['produtos']:raise ValueError('OP sem produto')
  if op['pedido']:
   ped=next((p for p in data['pedidos'] if p['numero']==op['pedido']),None)
   if not ped or ped['produto']!=op['produto']:raise ValueError('OP/pedido incompatíveis')
  if op['status']=='concluida' and (not op['data_conclusao'] or op['quantidade_produzida']<=0):raise ValueError('Conclusão inválida')
  if op['status'] in ('planejada','liberada') and op['quantidade_produzida']:raise ValueError('Produção de OP não iniciada')
 return True

@asynccontextmanager
async def lifespan(app):
 DB_PATH.parent.mkdir(exist_ok=True,parents=True);Base.metadata.create_all(engine)
 with SessionLocal() as db:
  load_seed(db);validate_seed(collect(db))
 yield
app=FastAPI(title='Fio Tech – PCP',version='1.0.0',lifespan=lifespan)
app.add_middleware(CORSMiddleware,allow_origins=['http://localhost:5173','http://127.0.0.1:5173'],allow_methods=['*'],allow_headers=['*'])
def get_db():
 with SessionLocal() as db:yield db

class OrderEdit(BaseModel):
 data_inicio_prevista:str|None=None
 data_fim_prevista:str|None=None
 prioridade:str|None=None
 observacao:str|None=None
 status:str|None=None
 recursos:list[str]|None=None
class OrderCreate(BaseModel):
 pedido:str|None=None
 produto:str
 quantidade_planejada:int=Field(gt=0)
 data_inicio_prevista:str
 data_fim_prevista:str
 prioridade:str='normal'
 confirmar_restricoes:bool=False
class Progress(BaseModel):
 quantidade_produzida:int=Field(ge=0)
 status:str|None=None
 data_conclusao:str|None=None
 observacao:str|None=None
class StockEdit(BaseModel):
 quantidade_disponivel:float=Field(ge=0)
 quantidade_reservada:float=Field(ge=0)
 estoque_minimo:float=Field(ge=0)
class ResourceEdit(BaseModel):status:str
class PedidoEdit(BaseModel): prioridade:str|None=None;status:str|None=None;data_entrega:str|None=None
class Move(BaseModel):direcao:int

def valid_date(s):
 try:return date.fromisoformat(s)
 except (TypeError, ValueError):raise HTTPException(422,'Data inválida: use AAAA-MM-DD')
def valid_priority(x):
 if x not in ('alta','normal','baixa'):raise HTTPException(422,'Prioridade inválida')

@app.get('/api/saude')
def health():return {'status':'ok','banco':'SQLite'}
@app.get('/api/dados')
def get_data(db:Session=Depends(get_db)):return collect(db)
@app.get('/api/necessidades/{pedido}')
def needs(pedido:str,db:Session=Depends(get_db)):
 data=collect(db);p=find(db,'pedidos',pedido).data
 return {'pedido':p,'materiais':inventory_rows(data,p['produto'],p['quantidade']),'roteiro':resources_for(data,p['produto'])}
@app.get('/api/necessidades-produto/{produto}/{quantidade}')
def needs_product(produto:str,quantidade:int,db:Session=Depends(get_db)):
 if quantidade<=0:raise HTTPException(422,'Quantidade inválida')
 data=collect(db);return {'materiais':inventory_rows(data,produto,quantidade),'roteiro':resources_for(data,produto)}
@app.get('/api/alertas')
def alerts(db:Session=Depends(get_db)):
 data=collect(db);return {o['numero']:order_alerts(data,o) for o in data['ordens_producao']}
@app.patch('/api/pedidos/{numero}')
def edit_pedido(numero:str,body:PedidoEdit,db:Session=Depends(get_db)):
 rec=find(db,'pedidos',numero);d=dict(rec.data);v=body.model_dump(exclude_unset=True)
 if 'prioridade' in v:valid_priority(v['prioridade'])
 if 'status' in v and v['status'] not in ('pendente','em_producao','atendido','cancelado'):raise HTTPException(422,'Status inválido')
 if 'data_entrega' in v and valid_date(v['data_entrega'])<valid_date(d['data_pedido']):raise HTTPException(422,'Entrega anterior ao pedido')
 d.update(v);store(db,rec,d);return d
@app.patch('/api/estoque/{material}')
def edit_stock(material:str,body:StockEdit,db:Session=Depends(get_db)):
 if body.quantidade_reservada>body.quantidade_disponivel:raise HTTPException(422,'Reserva maior do que disponível')
 rec=find(db,'estoque',material);d={**rec.data,**body.model_dump(), 'data_atualizacao':date.today().isoformat()};store(db,rec,d);return d
@app.patch('/api/recursos/{codigo}')
def edit_resource(codigo:str,body:ResourceEdit,db:Session=Depends(get_db)):
 if body.status not in ('disponivel','manutencao','inativo'):raise HTTPException(422,'Status inválido')
 rec=find(db,'recursos',codigo);d={**rec.data,'status':body.status};store(db,rec,d);return d
@app.patch('/api/ordens/{numero}')
def edit_order(numero:str,body:OrderEdit,db:Session=Depends(get_db)):
 rec=find(db,'ordens_producao',numero);d=dict(rec.data);change=body.model_dump(exclude_unset=True)
 if 'recursos' in change:
  data=collect(db);allowed={r['codigo'] for r in data['recursos']}
  if not change['recursos'] or any(r not in allowed for r in change['recursos']):raise HTTPException(422,'Recursos inválidos')
  d['recursos_programados']=change.pop('recursos')
 if 'prioridade' in change:valid_priority(change['prioridade'])
 if 'status' in change and change['status'] not in ('planejada','liberada','em_producao','concluida','cancelada'):raise HTTPException(422,'Status inválido')
 d.update(change)
 if valid_date(d['data_inicio_prevista'])<valid_date(d['data_emissao']):raise HTTPException(422,'Início anterior à emissão')
 if valid_date(d['data_fim_prevista'])<valid_date(d['data_inicio_prevista']):raise HTTPException(422,'Fim anterior ao início')
 if d['status'] in ('planejada','liberada') and d['quantidade_produzida']>0:raise HTTPException(422,'Ordem já tem produção')
 if d['status']=='concluida' and (not d['data_conclusao'] or not d['quantidade_produzida']):raise HTTPException(422,'Conclusão requer data e produção')
 store(db,rec,d);return d
@app.post('/api/ordens')
def create_order(body:OrderCreate,db:Session=Depends(get_db)):
 data=collect(db);products={p['codigo']:p for p in data['produtos']}
 if body.produto not in products:raise HTTPException(422,'Produto inexistente')
 if body.quantidade_planejada<products[body.produto]['lote_minimo']:raise HTTPException(422,'Quantidade inferior ao lote mínimo')
 if body.pedido:
  p=next((p for p in data['pedidos'] if p['numero']==body.pedido),None)
  if not p or p['produto']!=body.produto:raise HTTPException(422,'Pedido incompatível')
 valid_priority(body.prioridade)
 if valid_date(body.data_fim_prevista)<valid_date(body.data_inicio_prevista):raise HTTPException(422,'Fim anterior ao início')
 rows=inventory_rows(data,body.produto,body.quantidade_planejada)
 issues=[f"Falta {r['material']}: {r['falta']} {r['unidade']}" for r in rows if r['falta']>0]
 issues += [f"Recurso {r['codigo']} indisponível" for r in resources_for(data,body.produto) if r['status']!='disponivel']
 if body.pedido:
  ped=next(p for p in data['pedidos'] if p['numero']==body.pedido)
  if body.data_fim_prevista>ped['data_entrega']:issues.append('Previsão após a data de entrega')
 if issues and not body.confirmar_restricoes:raise HTTPException(409,{'restricoes':issues,'mensagem':'Confirme a criação mesmo com restrições'})
 numbers=[int(o['numero'].split('-')[-1]) for o in data['ordens_producao']]
 n=f'OP-{max(numbers,default=0)+1:04d}'
 seq=max((o['sequencia_programacao'] for o in data['ordens_producao'] if o['status'] not in ('concluida','cancelada')),default=0)+1
 em=min(date.today(),valid_date(body.data_inicio_prevista)).isoformat()
 d=dict(numero=n,produto=body.produto,pedido=body.pedido,prioridade=body.prioridade,sequencia_programacao=seq,quantidade_planejada=body.quantidade_planejada,quantidade_produzida=0,data_emissao=em,data_inicio_prevista=body.data_inicio_prevista,data_fim_prevista=body.data_fim_prevista,data_conclusao=None,status='planejada',observacao='; '.join(issues) if issues else None)
 db.add(Record(key=f'ordens_producao:{n}',kind='ordens_producao',data=d));db.commit();return d
@app.post('/api/ordens/{numero}/mover')
def move_order(numero:str,body:Move,db:Session=Depends(get_db)):
 if body.direcao not in (-1,1):raise HTTPException(422,'Direção deve ser -1 ou 1')
 data=collect(db);current=next((o for o in data['ordens_producao'] if o['numero']==numero),None)
 if not current:raise HTTPException(404,'Ordem não encontrada')
 if current['status'] in ('concluida','cancelada'):raise HTTPException(422,'Ordem encerrada não pode ser reordenada')
 active=sorted((o for o in data['ordens_producao'] if o['status'] not in ('concluida','cancelada')),key=lambda x:x['sequencia_programacao'])
 idx=next(i for i,o in enumerate(active) if o['numero']==numero);j=idx+body.direcao
 if j<0 or j>=len(active):return {'alterado':False}
 a,b=active[idx],active[j];ra=find(db,'ordens_producao',a['numero']);rb=find(db,'ordens_producao',b['numero'])
 ra.data={**a,'sequencia_programacao':b['sequencia_programacao']};rb.data={**b,'sequencia_programacao':a['sequencia_programacao']}
 db.add_all([ra,rb]);db.commit();return {'alterado':True}
@app.post('/api/ordens/{numero}/progresso')
def update_progress(numero:str,body:Progress,db:Session=Depends(get_db)):
 rec=find(db,'ordens_producao',numero);d=dict(rec.data)
 if body.quantidade_produzida>d['quantidade_planejada']:raise HTTPException(422,'Produção maior que o planejado')
 if d['status']=='cancelada':raise HTTPException(422,'Ordem cancelada')
 status=body.status or ('em_producao' if body.quantidade_produzida>0 else d['status'])
 if status not in ('planejada','liberada','em_producao','concluida'):raise HTTPException(422,'Status inválido')
 if status in ('planejada','liberada') and body.quantidade_produzida>0:raise HTTPException(422,'Status incompatível com quantidade produzida')
 con=body.data_conclusao or (date.today().isoformat() if status=='concluida' else None)
 if status=='concluida' and body.quantidade_produzida==0:raise HTTPException(422,'Conclusão sem produção')
 d.update(quantidade_produzida=body.quantidade_produzida,status=status,data_conclusao=con)
 if body.observacao is not None:d['observacao']=body.observacao
 store(db,rec,d);return d
@app.get('/api/exportar/{tipo}')
def export_records(tipo:str,db:Session=Depends(get_db)):
 if tipo not in SOURCES:raise HTTPException(404,'Arquivo não encontrado')
 return collect(db)[tipo]

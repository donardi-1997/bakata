"""Rehearse host_prepare.py on a fake host tree, inside a network-less container. Run by deploy.py package."""
import datetime as dt,hashlib,importlib.util,io,json,os,shutil,subprocess,sys,contextlib
from pathlib import Path
PKG=Path('/pkg'); T=Path('/t'); sys.path.insert(0,'/pkg/tools'); C8=json.loads((PKG/'release.json').read_text())['commit'][:8]
import bakata_candidate_runtime_layer as layer, bakata_prod_release_executor as ex
fonts={n:('fuente '+n).encode() for n in layer.FONTS}; layer.FONTS={n:hashlib.sha256(b).hexdigest() for n,b in fonts.items()}
def load(pkg):
    s=importlib.util.spec_from_file_location('prep',pkg/'host_prepare.py'); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); return m
def world(root):
    if root.exists():
        for d,_,_ in os.walk(root): os.chmod(d,0o700)
        shutil.rmtree(root)
    srv,etc,var=root/'srv/bakata',root/'etc/bakata',root/'var/lib/bakata/production'
    for d in (srv/'releases',etc,var,root/'root',root/'var/backups/bakata-prod-candidate'): d.mkdir(parents=True)
    am=b'{"fixture":1}\n'; a=srv/'auxiliary/x'; a.mkdir(parents=True)
    for n,b in {**fonts,'auxiliary-manifest.json':am}.items(): (a/n).write_bytes(b); (a/n).chmod(0o444)
    m=load(PKG); prev=srv/'releases'/m.PREVIOUS; prev.mkdir(); (prev/'runtime-manifest.json').write_text(json.dumps({'auxiliary_manifest_sha256':hashlib.sha256(am).hexdigest()}))
    os.symlink(prev,srv/'current'); (var/'release-journal.json').write_text(json.dumps({'state':'succeeded','target':str(prev)}))
    (etc/'migration-policy.json').write_text(json.dumps({'schema':'bakata-migration-policy-v1','release_digest':m.PREVIOUS.split('-')[1],'policy':'backward-compatible','evidence':'x'})); (etc/'migration-policy.json').chmod(0o400)
    return srv,etc,var
def go(root,pkg=PKG,backup='mkdir -p "$BK_TEST_ROOT/var/backups/bakata-prod-candidate/backup-$(date -u +%Y%m%dT%H%M%SZ)"'):
    os.environ.update(BK_TEST_ROOT=str(root),BK_TEST_BACKUP=backup); out=io.StringIO()
    with contextlib.redirect_stdout(out):
        try: load(pkg).main(); code=''
        except SystemExit as e: code=str(e.code)
    return code,out.getvalue()
def snap(root): return {str(p.relative_to(root)):(p.read_bytes() if p.is_file() else None) for p in root.rglob('*') if 'bakata-release-stage-' not in str(p)}
bad=0
def ok(n,c,x=''):
    global bad; print('ok  ' if c else 'FAIL',n,x); bad+=not c
r=T/'a'; srv,etc,var=world(r); code,out=go(r); print(out[-420:]); ok('camino normal',code=='',code)
rel=[p for p in (srv/'releases').iterdir() if p.name.startswith(C8)]; ok('un solo release',len(rel)==1)
ident=rel[0].name.split('-')[1]; ok('el digest es el del manifiesto',hashlib.sha256((rel[0]/'runtime-manifest.json').read_bytes()).hexdigest()==ident)
try: ex.verify_release(rel[0]); ok('lo acepta el verificador del ejecutor',True)
except Exception as e: ok('lo acepta el verificador del ejecutor',False,repr(e))
s=importlib.util.spec_from_file_location('w','/release_executor.py'); sys.modules.setdefault('bakata_prod_runtime_adapter',type(sys)('bakata_prod_runtime_adapter')); sys.modules['bakata_prod_runtime_adapter'].RuntimeAdapter=object
try:
    w=importlib.util.module_from_spec(s); s.loader.exec_module(w); w.POLICY=etc/'migration-policy.json'; ok('lo acepta el control de politica',w.release_policy(rel[0])==load(PKG).DATA['policy'])
except Exception as e: ok('lo acepta el control de politica',False,repr(e))
ok('politica 0400',oct((etc/'migration-policy.json').stat().st_mode)[-3:]=='400'); ok('current no cambio',os.readlink(srv/'current').endswith(load(PKG).PREVIOUS))
ok('rollback guardado',json.loads((r/('root/bakata-rollback-'+C8)/'migration-policy.json').read_text())['release_digest']==load(PKG).PREVIOUS.split('-')[1])
import zipfile; ok('todo el paquete y las fuentes dentro',all((rel[0]/x).is_file() for x in [n for n in zipfile.ZipFile(PKG/'bakata-release.zip').namelist() if n.startswith('wp-content/')]+['wp-content/themes/bakata/assets/fonts/'+n for n in fonts]))
import time; time.sleep(1.1); code,_=go(r); ok('repetirlo es seguro',code=='' and len([p for p in (srv/'releases').iterdir() if p.name.startswith(C8)])==1,code)
def stops(name,mut,want,backup=None,pkg=PKG):
    r=T/'b'; w=world(r); mut(*w); before=snap(r); code,_=go(r,pkg,*( [backup] if backup else [])); after=snap(r)
    pol='etc/bakata/migration-policy.json'; ok('se detiene: '+name,want in code and before[pol]==after[pol],code.replace('\n',' ')[:95])
stops('otro release en produccion',lambda s,e,v:((s/'current').unlink(),os.symlink('/srv/bakata/releases/otro',s/'current')),'release esperado')
stops('ultimo despliegue sin terminar',lambda s,e,v:(v/'release-journal.json').write_text(json.dumps({'state':'reconciliation-required','target':'x'})),'termino bien')
stops('instalacion en curso',lambda s,e,v:(v/'installation-in-progress').write_text(''),'en curso')
stops('fuentes alteradas',lambda s,e,v:((s/'auxiliary/x/inter.woff2').chmod(0o644),(s/'auxiliary/x/inter.woff2').write_bytes(b'z'),(s/'auxiliary/x/inter.woff2').chmod(0o444)),'verificado')
stops('respaldo que no crea nada',lambda s,e,v:(s.parents[1]/('var/backups/bakata-prod-candidate/backup-'+dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ'))).mkdir(),'creo un respaldo','true')
def damaged(s,e,v):
    go(s.parents[1]); f=next(s.glob('releases/'+C8+'*'))/'wp-content/themes/bakata/style.css'; os.chmod(f.parent,0o755); f.unlink(); f.write_bytes(b'x')
stops('repetir con un archivo del release alterado',damaged,'coincide con su manifiesto')
stops('falla el respaldo',lambda s,e,v:None,'respaldo terminado','exit 2')
stops('WordPress caido',lambda s,e,v:(s.parents[1]/'wordpress-down').write_text(''),'WordPress responde')
stops('falla el respaldo y WordPress no vuelve',lambda s,e,v:None,'WordPress NO responde','touch "$BK_TEST_ROOT/wordpress-down"; exit 2')
shutil.copytree(PKG,'/tmp/p2'); (Path('/tmp/p2')/'bakata-release.zip').write_bytes(b'otro'); stops('paquete alterado',lambda s,e,v:None,'paquete',pkg=Path('/tmp/p2'))
print('fallos:',bad); sys.exit(bool(bad))

<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

use Bakata\Core\Intelligence\AdminCharts;

/** Campaigns section: who said yes, the message as the customer reads it, an explicit confirmation and what happened afterwards. */
final class CampaignAdmin
{
    /** Stands for the customer in the previews. */
    public const SAMPLE='Laura Méndez';
    private const SOURCES=['checkout'=>'al comprar','registration'=>'al registrarse','account'=>'desde su cuenta','user_keyword'=>'por WhatsApp'];
    private const HOLDS=[
        'sending_off'=>'El envío real está apagado: puedes dejar campañas listas, pero ninguna sale.',
        'campaigns_off'=>'El envío de campañas está apagado en la configuración del servidor: puedes dejarlas listas, pero ninguna sale.',
        'template'=>'La plantilla cambió después de confirmarla, Meta la pausó o dejó de estar permitida en Plantillas. Si cambió, detén la campaña y usa una copia para revisar el texto nuevo.',
        'hours'=>'Ahora es fuera del horario para escribir a clientes. Sigue sola cuando abra.',
        'budget'=>'Se alcanzó el monto mensual. Súbelo en Ajustes y sigue sola.',
        'account_limit'=>'Meta no permite escribir a más personas por hoy. Sigue sola cuando lo permita.'];
    /** Why a message did not reach someone. Raw provider texts are never shown. */
    private const REASONS=[
        '131049'=>'Meta decidió no entregarles más publicidad por ahora','131050'=>'Pidieron en WhatsApp no recibir más ofertas tuyas','131026'=>'Su número no puede recibir el mensaje: no tiene WhatsApp o es una versión vieja',
        '130472'=>'Meta no se lo entregó por una prueba suya','131048'=>'Meta frenó tus envíos por calidad: revisa tu cuenta','no_consent'=>'Retiraron su permiso','suppressed'=>'Pidieron no recibir mensajes',
        'frequency_cap'=>'Ya habían recibido publicidad','budget'=>'Se alcanzó el monto mensual','contact_not_found'=>'Sus datos se borraron'];

    public static function register(): void { add_action('admin_post_bakata_bcc_campaign',[self::class,'handle']); }

    private static function url(int|string $which=''): string { return AdminViews::url(['view'=>'campanas','campana'=>$which]); }
    private static function marketing(Store $store): Marketing { return Runtime::campaigns($store,$store->config,new Policy($store,$store->config,$store->clock)); }
    private static function n(int $n): string { return number_format($n,0,',','.'); }
    private static function people(int $n): string { return self::n($n).($n===1?' persona':' personas'); }

    public static function view(Store $store,Config $config): string
    {
        $m=self::marketing($store);$p=Presenter::fromConfig($config,$store->clock->now());$which=isset($_GET['campana'])&&is_string($_GET['campana'])?sanitize_key($_GET['campana']):'';
        if($which==='nueva')return '<div class="bk-wa-page">'.self::choose($store).'</div>';
        $c=absint($which)>0?$m->find(absint($which)):null;
        return '<div class="bk-wa-page">'.($c===null?self::index($m,$p,$store->clock->now()):($c['status']==='draft'?self::editor($store,$m,$c,$p):self::detail($m,$c,$p,$store->clock->now()))).'</div>';
    }

    private static function head(string $title,string $text,string $action='',bool $back=true): string
    {
        return '<div class="bk-wa-titlebar"><div>'.($back?'<a class="bk-wf-back" href="'.esc_url(self::url()).'">'.AdminViews::icon('back').'<span>Campañas</span></a>':'').'<h2>'.esc_html($title).'</h2>'
            .($text!==''?'<p class="bk-muted">'.esc_html($text).'</p>':'').'</div>'.$action.'</div>';
    }
    private static function warn(string $text): string { return '<p class="bk-wa-window is-warning">'.AdminViews::icon('alert').'<span>'.esc_html($text).'</span></p>'; }
    private static function button(string $operation,int $id,string $label,string $icon,string $confirm='',string $class='button'): string
    { return AdminViews::form('campaign',['operation'=>$operation,'campaign_id'=>$id],'',$confirm!==''?' data-wa-confirm="'.esc_attr($confirm).'"':'').'<button type="submit" class="'.esc_attr($class).'">'.AdminViews::icon($icon).'<span>'.esc_html($label).'</span></button></form>'; }
    private static function again(int $id): string { return self::button('duplicate',$id,'Usar de nuevo','copy'); }
    private static function remove(array $c): string { return self::button('delete',(int)$c['id'],'Eliminar','trash','¿Eliminar el borrador «'.$c['name'].'»?','button bk-wa-delete'); }

    // ---------------------------------------------------------------- List

    private static function index(Marketing $m,Presenter $p,int $now): string
    {
        $who=$m->permissions();$hold=$m->hold();$all=$m->all();$facts=[];
        foreach($who['sources'] as $source=>$n)$facts[self::SOURCES[$source]??'de otra forma']=($facts[self::SOURCES[$source]??'de otra forma']??0)+$n;
        $lines=array_map(static fn(int $n,string $how):string=>self::n($n).' '.$how,$facts,array_keys($facts));
        if($who['no']>0)$lines[]=self::n($who['no']).($who['no']===1?' pidió no recibirlas':' pidieron no recibirlas');
        if($who['unknown']>0)$lines[]=self::n($who['unknown']).($who['unknown']===1?' no ha dado permiso y no se le envía':' no han dado permiso y no se les envía');
        $out='<section class="bk-card">'.self::head('Campañas','Ofertas y promociones de temporada por WhatsApp, solo para quienes aceptaron recibirlas.','<a class="button button-primary" href="'.esc_url(self::url('nueva')).'">'.AdminViews::icon('plus').'<span>Crear campaña</span></a>',false)
            .Admin::notice(['campaign_deleted','campaign_gone']).(in_array($hold,['sending_off','campaigns_off'],true)?self::warn(self::HOLDS[$hold]):'')
            .'<div class="bk-ca-people"><p class="bk-ca-people__total">'.($who['yes']>0?'<strong>'.self::n($who['yes']).'</strong> '.($who['yes']===1?'persona aceptó recibir ofertas':'personas aceptaron recibir ofertas'):'Nadie ha aceptado todavía recibir ofertas').'</p>'
            .($lines!==[]?'<ul>'.implode('',array_map(static fn(string $l):string=>'<li>'.esc_html($l).'</li>',$lines)).'</ul>':'')
            .'<p class="bk-wa-note">La casilla para aceptar: '.esc_html(lcfirst(OptIn::status())).' <a href="'.esc_url(AdminViews::url(['view'=>'ajustes'])).'">Ver en Ajustes</a></p></div>';
        if($all===[])return $out.'<div class="bk-wa-blank"><span>'.AdminViews::icon('megaphone').'</span><strong>Todavía no tienes campañas</strong><p>Elige un mensaje aprobado por Meta, di quién lo recibe y míralo como lo verá el cliente antes de enviarlo.</p></div></section>';
        $out.='<ul class="bk-wf-list">';
        foreach($all as $c){
            $id=(int)$c['id'];$draft=$c['status']==='draft';$r=$draft?null:$m->results($id);$state=self::state($c,$r,$draft?'':$m->hold($c),$now);
            $facts=$draft?'Editada '.$p->moment((int)$c['updated_at']):($state==='scheduled'?'Sale el '.$p->date((int)$c['scheduled_at']):self::n(self::sent($r)).' enviados · '.self::n($r['read']).' leídos · '.self::n($r['answered']).' respondieron');
            $out.='<li><span class="bk-wf-icon is-trigger">'.AdminViews::icon('megaphone').'</span><div class="bk-wf-list__main"><h3><a href="'.esc_url(self::url($id)).'">'.esc_html((string)$c['name']).'</a></h3><p>'.esc_html(self::audience($c['segment'])).'</p><p class="bk-wa-note">'.esc_html($facts).'</p></div>'
                .self::badge($state).'<div class="bk-wa-actions"><a class="button" href="'.esc_url(self::url($id)).'">'.AdminViews::icon('split').'<span>Abrir</span></a>'.self::again($id).($draft?self::remove($c):'').'</div></li>';
        }
        return $out.'</ul></section>';
    }

    private const STATES=['draft'=>['Borrador','muted'],'scheduled'=>['Programada','primary'],'sending'=>['Enviando','primary'],'held'=>['En espera','warning'],'sent'=>['Enviada','success'],'unsure'=>['Sin confirmar','warning'],'none'=>['Nadie la recibió','error'],'stopped'=>['Detenida','muted'],'expired'=>['Terminó su plazo','muted']];

    private static function sent(array $r): int { return $r['sent']+$r['delivered']+$r['read']; }

    /** What a campaign is doing: a key of STATES. @param ?array $r its results, only optional for a draft @param string $hold why this campaign cannot leave now */
    private static function state(array $c,?array $r,string $hold,int $now): string
    {
        if(in_array($c['status'],['draft','stopped','expired'],true))return $c['status'];
        if($c['status']==='approved'&&(int)$c['scheduled_at']>$now)return 'scheduled';
        if($c['status']==='approved'||$r['waiting']>0)return $hold===''?'sending':'held';
        return self::sent($r)>0?'sent':($r['unknown']>0?'unsure':'none');
    }
    private static function badge(string $state): string { return AdminCharts::badge(...self::STATES[$state]); }

    private static function audience(array $segment): string
    {
        $any=implode(', ',$segment['tags_any']??[]);$none=implode(', ',$segment['tags_none']??[]);
        return ($any!==''?'Para quienes tienen: '.$any:'Para todos los que aceptaron').($none!==''?', excepto: '.$none:'');
    }

    // ---------------------------------------------------------------- Choosing the message

    private static function choose(Store $store): string
    {
        $cards=['',''];
        foreach($store->db->all('SELECT * FROM '.$store->db->table('templates').' WHERE purpose=? ORDER BY name,language LIMIT 200',['marketing']) as $row){
            $t=new CampaignTemplate($row);$why=self::unusable($row,$t);
            $cards[$why===''?0:1].='<li>'.self::preview($t,['params'=>array_column($t->fields(),'example','key')]).'<h3>'.esc_html((string)$row['name']).'</h3>'
                .($why===''?AdminViews::form('campaign',['operation'=>'create','template'=>$row['name'].':'.$row['language']]).'<button type="submit" class="button button-primary">Usar este mensaje</button></form>':'<p class="bk-wa-note">'.esc_html($why).'</p>').'</li>';
        }
        $out='<section class="bk-card">'.self::head('Elige el mensaje','Meta solo permite escribir primero con mensajes que ya aprobó. Estos son los tuyos de marketing.').Admin::notice(['campaign_template']);
        if($cards[0]!==''||$cards[1]!=='')return $out.'<ul class="bk-ca-messages">'.$cards[0].$cards[1].'</ul></section>';
        return $out.'<div class="bk-wa-blank"><span>'.AdminViews::icon('template').'</span><strong>Todavía no tienes mensajes de marketing</strong></div><ol class="bk-ca-steps"><li>En el Administrador de WhatsApp de Meta crea una plantilla de categoría Marketing.</li><li>Agrega al pie: «Responde BAJA para no recibir más ofertas».</li>'
            .'<li>Cuando Meta la apruebe, vuelve a <a href="'.esc_url(AdminViews::url(['view'=>'plantillas'])).'">Plantillas</a> y sincroniza.</li></ol></section>';
    }

    /** Why this message cannot be used, or ''. */
    private static function unusable(?array $row,CampaignTemplate $t): string
    {
        if($row===null||$row['purpose']!=='marketing')return 'Este mensaje ya no está entre los de marketing.';
        if($row['status']!=='APPROVED')return Presenter::templateStatus((string)$row['status'])['label'].': Meta no permite usarlo ahora.';
        if(!TemplateAllowlist::fromWordPress()->allowed((string)$row['name'],(string)$row['language']))return 'No está entre las permitidas. Permítela en Plantillas para usarla.';
        return $t->unsupported()===''?'':'Tiene '.$t->unsupported().', que todavía no se puede enviar desde aquí.';
    }

    /** The message as the customer reads it. WhatsApp turns *this* into bold, _this_ into italics and ~this~ into struck text. */
    private static function preview(CampaignTemplate $t,array $segment): string
    {
        $raw=$t->read([],null);$image=CampaignTemplate::value($segment,'header:image',null);
        $write=static function(string $part,string $text) use($segment):string{
            $html=(string)preg_replace(['/(?<!\w)\*([^*\n]+)\*(?!\w)/u','/(?<!\w)_([^_\n]+)_(?!\w)/u','/(?<!\w)~([^~\n]+)~(?!\w)/u'],['<strong>$1</strong>','<em>$1</em>','<s>$1</s>'],esc_html($text));
            return (string)preg_replace_callback('/\{\{\s*([A-Za-z0-9_]+)\s*\}\}/',static function(array $m) use($part,$segment):string{
                $key=$part.':'.$m[1];$value=CampaignTemplate::value($segment,$key,self::SAMPLE);
                return '<span class="bk-ca-value" data-ca-value="'.esc_attr($key).'">'.esc_html($value!==''?$value:$m[0]).'</span>';
            },$html);
        };
        $out='<div class="bk-ca-phone"><div class="bk-ca-bubble">';
        if(in_array('header:image',array_column($t->fields(),'key'),true))$out.='<div class="bk-ca-image" data-ca-image>'.(preg_match('#\Ahttps?://#',$image)===1?'<img src="'.esc_url($image).'" alt=""/>':'<span>Imagen</span>').'</div>';
        if($raw['title']!=='')$out.='<p class="bk-ca-title">'.$write('header',$raw['title']).'</p>';
        $out.='<p class="bk-ca-body">'.$write('body',$raw['body']).'</p>'.($raw['footer']!==''?'<p class="bk-ca-footer">'.esc_html($raw['footer']).'</p>':'').'</div>';
        foreach($raw['buttons'] as $label)$out.='<span class="bk-ca-button">'.esc_html($label).'</span>';
        return $out.'</div>';
    }

    // ---------------------------------------------------------------- Draft

    /** What stops this draft from being sent, in words. @return list<string> */
    private static function problems(Marketing $m,array $c,int $now,int $people): array
    {
        $row=$m->template($c);$t=new CampaignTemplate($row);$out=array_values(array_filter([self::unusable($row,$t)]));$named=false;
        foreach($t->fields() as $field){
            $typed=(string)($c['segment']['params'][$field['key']]??'');$value=CampaignTemplate::value($c['segment'],$field['key'],self::SAMPLE);$named=$named||$value!==$typed&&preg_match('/\{\{\s*(primer_)?nombre\s*\}\}/',$typed)===1;
            if($value==='')$out[]='Falta: '.$field['label'].'.';
            elseif(str_contains($value,'{{'))$out[]='En «'.$field['label'].'» hay un dato entre llaves que no existe. Usa {{primer_nombre}} o {{nombre}}.';
            elseif($field['kind']==='image'&&preg_match('#\Ahttps://[^\s"<>]+\.(?:jpe?g|png)(?:\?[^\s"<>]*)?\z#i',$value)!==1)$out[]='La imagen debe ser JPG o PNG y su enlace debe empezar por https://.';
            elseif($field['kind']==='code'&&mb_strlen($value)>20)$out[]='El código de descuento puede tener hasta 20 caracteres.';
        }
        if($named&&($c['segment']['no_name']??'')==='')$out[]='Falta: qué decir cuando no sabemos el nombre.';
        $at=(int)$c['scheduled_at'];$until=(int)($c['segment']['until']??0);
        if($at>0&&$at<$now)$out[]='La fecha de envío ya pasó. Cámbiala, o bórrala para enviar al confirmar.';
        if($until>0&&$until<max($at,$now))$out[]='El último día es antes de empezar.';
        if($people===0)$out[]='Por ahora nadie recibiría esta campaña.';
        return $out;
    }

    private static function editor(Store $store,Marketing $m,array $c,Presenter $p): string
    {
        $id=(int)$c['id'];$segment=$c['segment'];$row=$m->template($c);$t=new CampaignTemplate($row);$now=$store->clock->now();$who=$m->audience($segment,(int)$c['scheduled_at']);$problems=self::problems($m,$c,$now,$who['in']);$off=!$store->config->campaignsAllowed();
        $field=static fn(string $label,string $control,string $help=''):string=>'<label class="bk-wa-field"><span>'.esc_html($label).'</span>'.$control.($help!==''?'<small>'.esc_html($help).'</small>':'').'</label>';
        $data='';
        foreach($t->fields() as $f){
            $help=match($f['kind']){'image'=>'JPG o PNG de tu biblioteca de Medios, con enlace https.','link'=>'Se agrega a '.preg_replace('/\{\{.*\z/','',$f['example']),'code'=>'Hasta 20 caracteres.',default=>$f['example']!==''?'Por ejemplo: '.$f['example']:''};
            $data.=$field($f['label'],'<input type="'.($f['kind']==='image'?'url':'text').'" name="params['.esc_attr($f['key']).']" value="'.esc_attr((string)($segment['params'][$f['key']]??'')).'" maxlength="1000" data-ca-kind="'.esc_attr($f['kind']).'"/>',$help);
        }
        if($data!=='')$data='<fieldset><legend>Datos del mensaje</legend><p class="bk-wa-note">Escribe {{primer_nombre}} donde quieras el nombre de cada cliente.</p>'.$data.$field('Si no sabemos el nombre, decir','<input type="text" name="no_name" value="'.esc_attr((string)($segment['no_name']??'')).'" maxlength="40"/>').'</fieldset>';
        $tags=array_values(array_unique([...WorkflowAdmin::tags($store),...($segment['tags_any']??[]),...($segment['tags_none']??[])]));
        $pick=static function(string $name,string $legend) use($tags,$segment):string{$out='<details class="bk-ca-group"'.(($segment[$name]??[])!==[]?' open':'').'><summary>'.esc_html($legend).'</summary><div class="bk-ca-tags" role="group" aria-label="'.esc_attr($legend).'">';foreach($tags as $tag)$out.='<label class="bk-wa-check"><input type="checkbox" name="'.$name.'[]" value="'.esc_attr($tag).'"'.(in_array($tag,$segment[$name]??[],true)?' checked':'').'/> <span>'.esc_html($tag).'</span></label>';return $out.'</div></details>';};
        $local=static fn(int $at,string $format):string=>$at>0?(new \DateTimeImmutable('@'.$at))->setTimezone(new \DateTimeZone('America/Bogota'))->format($format):'';
        $form=AdminViews::form('campaign',['operation'=>'save','campaign_id'=>$id],'bk-card bk-wa-settings bk-ca-form',' data-ca-form data-ca-sample="'.esc_attr(self::SAMPLE).'"').$field('Nombre de la campaña','<input type="text" name="name" value="'.esc_attr((string)$c['name']).'" maxlength="120" required/>','Solo lo ves tú.').$data
            .'<fieldset><legend>Quién la recibe</legend>'.($tags===[]?'<p>Todos los que aceptaron recibir ofertas. Cuando pongas etiquetas en los chats podrás elegir grupos.</p>':'<p>Todos los que aceptaron recibir ofertas, a menos que elijas etiquetas.</p>'.$pick('tags_any','Solo a quienes tengan alguna de estas etiquetas').$pick('tags_none','Dejar por fuera a quienes tengan alguna de estas'))
            .'<p class="bk-wa-note">Quien compró antes sin dar permiso no está incluido.</p></fieldset>'
            .'<fieldset><legend>Cuándo</legend>'.$field('Enviar a partir de','<input type="datetime-local" name="scheduled" value="'.esc_attr($local((int)$c['scheduled_at'],'Y-m-d\TH:i')).'"/>','Vacío: al confirmar. Siempre dentro del horario permitido.')
            .$field('No enviar después del','<input type="date" name="until" value="'.esc_attr($local((int)($segment['until']??0),'Y-m-d')).'"/>','Opcional: para ofertas que se vencen.').'</fieldset>'
            .'<div class="bk-wa-savebar"><button type="submit" class="button button-primary">Guardar y actualizar</button></div></form>';
        $out=[];foreach(['no_permission'=>['no ha dado permiso','no han dado permiso'],'tags'=>['queda fuera por sus etiquetas','quedan fuera por sus etiquetas'],'recent'=>['ya recibió publicidad hace poco','ya recibieron publicidad hace poco'],'silenced'=>['pidió no recibir mensajes','pidieron no recibir mensajes']] as $why=>[$one,$many])if($who[$why]>0)$out[]='<li>'.self::n($who[$why]).' '.($who[$why]===1?$one:$many).'</li>';
        $limit=AccountLimit::get();$day=AccountLimit::forCampaigns();
        $pace=$limit===null?'No sabemos a cuántas personas al día te deja escribir Meta: las cuentas nuevas empiezan en 250. Sincroniza en Plantillas para leerlo.':($day>0&&$who['in']>$day?'Meta te deja escribir a '.self::people($limit).' al día: saldrá en unos '.(int)ceil($who['in']/$day).' días.':'');
        $side='<section class="bk-card"><h3>Así la lee el cliente</h3>'.self::preview($t,$segment).($t->tellsHowToStop()?'':self::warn('El mensaje no dice cómo dejar de recibir ofertas. Agrega a la plantilla, en Meta, «Responde BAJA para no recibir más ofertas».')).'</section>'
            .'<section class="bk-card"><h3>Quién la recibe</h3><p class="bk-ca-people__total"><strong data-ca-count>'.self::n($who['in']).'</strong> '.($who['in']===1?'persona':'personas').((int)$c['scheduled_at']>$now?', con los datos de hoy':'').'</p>'.($out!==[]?'<ul class="bk-ca-out">'.implode('',$out).'</ul>':'').($pace!==''?'<p class="bk-wa-note">'.esc_html($pace).'</p>':'').'</section>'
            .'<section class="bk-card"><h3>Enviar</h3>'.($problems!==[]?'<ul class="bk-ca-problems">'.implode('',array_map(static fn(string $x):string=>'<li>'.esc_html($x).'</li>',$problems)).'</ul>':'')
            .($off?self::warn(self::HOLDS[$store->config->liveSendAllowed()?'campaigns_off':'sending_off'].' Este borrador queda guardado.'):'')
            .AdminViews::form('campaign',['operation'=>'confirm','campaign_id'=>$id,'revision'=>Marketing::revision($c,$row),'expected'=>$who['in']],'bk-ca-confirm',' data-ca-confirm').'<label class="bk-wa-check"><input type="checkbox" name="understood" value="1" required/> <span>'.esc_html('Revisé el mensaje. Entiendo que Meta cobra cada mensaje publicitario que entrega'.((int)$c['scheduled_at']>$now?', y que también la recibe quien acepte ofertas antes de esa fecha.':'.')).'</span></label>'
            .'<button type="submit" class="button button-primary"'.($problems!==[]||$off?' disabled':'').' data-ca-send>'.esc_html(((int)$c['scheduled_at']>$now?'Programar para ':'Enviar a ').self::people($who['in'])).'</button><p class="bk-wa-note" data-ca-dirty role="status" hidden>Guarda los cambios antes de enviar.</p></form></section>';
        return self::head((string)$c['name'],'Borrador · '.$c['template'],self::remove($c)).Admin::notice(['campaign_created','campaign_saved','campaign_duplicated','campaign_unconfirmed','campaign_changed','campaign_audience','campaign_incomplete','campaign_off','campaign_gone']).'<div class="bk-ca-editor">'.$form.'<div class="bk-ca-side">'.$side.'</div></div>';
    }

    // ---------------------------------------------------------------- Afterwards

    private static function detail(Marketing $m,array $c,Presenter $p,int $now): string
    {
        $id=(int)$c['id'];$r=$m->results($id);$hold=$m->hold($c);$state=self::state($c,$r,$hold,$now);$open=in_array($state,['scheduled','sending','held'],true);
        // In the queue, plus who is left after the last person reached, without passing the number confirmed.
        $pending=$r['waiting']+($c['status']==='approved'?min($m->audience($c['segment'],(int)$c['scheduled_at'],(int)($c['stats']['reached']??0))['in'],(int)($c['stats']['most']??PHP_INT_MAX)-(int)($c['stats']['queued']??0)):0);
        $user=(int)$c['approved_by']>0?get_userdata((int)$c['approved_by']):false;$failed=array_sum($r['problems']);
        $figures=[['Enviados',self::sent($r)],['Entregados',$r['delivered']+$r['read']],['Leídos',$r['read']],['Respondieron',$r['answered']]];if($open)$figures[]=['Faltan',$pending];if($failed+$r['unknown']>0)$figures[]=['No llegaron',$failed+$r['unknown']];if($r['cancelled']>0)$figures[]=['Cancelados',$r['cancelled']];
        $out='<div class="bk-ca-editor"><section class="bk-card">'.self::head((string)$c['name'],self::audience($c['segment']).' · Mensaje: '.$c['template'],self::badge($state)).Admin::notice(['campaign_confirmed','campaign_stopped','campaign_gone'])
            .($state==='held'?self::warn(self::HOLDS[$hold]):($state==='scheduled'?'<p>Sale el '.esc_html($p->date((int)$c['scheduled_at'])).'.</p>':''))
            .'<dl class="bk-ca-figures">';
        foreach($figures as [$name,$n])$out.='<div><dt>'.esc_html($name).'</dt><dd>'.self::n($n).'</dd></div>';
        $out.='</dl>';
        if($failed+$r['unknown']>0){
            $out.='<h3>Por qué no llegaron</h3><ul class="bk-ca-out">';foreach($r['problems'] as $why=>$n)$out.='<li>'.self::n($n).' · '.esc_html(self::REASONS[$why]??(is_numeric($why)?'Meta no aceptó el mensaje (código '.$why.')':'No se pudo enviar')).'</li>';
            $out.=($r['unknown']>0?'<li>'.self::n($r['unknown']).' · No se sabe si llegaron: Meta no respondió</li>':'').'</ul>';
        }
        $until=(int)($c['segment']['until']??0);
        return $out.'<p class="bk-wa-note">Confirmada '.esc_html($p->moment((int)$c['approved_at']).($user!==false?' por '.$user->display_name:'').($until>0?'. No sale después del '.$p->date($until):'')).'</p>'
            .'<div class="bk-wa-actions">'.($open?self::button('stop',$id,'Detener','pause','¿Detener la campaña? Lo que no ha salido ya no saldrá.','button bk-wa-delete').'<a class="button" href="'.esc_url(self::url($id)).'">Actualizar</a>':'').self::again($id).'</div></section>'
            .'<section class="bk-card"><h3>El mensaje</h3>'.self::preview(new CampaignTemplate(isset($c['stats']['message'])?['components'=>Store::json($c['stats']['message'])]:$m->template($c)),$c['segment']).'</section></div>';
    }

    // ---------------------------------------------------------------- Handler

    public static function handle(): void
    {
        Admin::guard();check_admin_referer('bcc_campaign');
        [$code,$id]=self::apply(Admin::store(),wp_unslash($_POST),get_current_user_id());
        Admin::back($code,['view'=>'campanas','campana'=>$code==='campaign_template'?'nueva':$id]);
    }

    /** One operation of the section. @param array<string,mixed> $post @return array{0:string,1:int} fixed notice and the campaign to show; 0 is the list */
    public static function apply(Store $store,array $post,int $user): array
    {
        $m=self::marketing($store);$text=static fn(string $key):string=>is_string($post[$key]??null)?$post[$key]:'';$list=static fn(string $key):array=>is_array($post[$key]??null)?$post[$key]:[];
        $id=absint($text('campaign_id'));$c=$id>0?$m->find($id):null;$gone=['campaign_gone',$c===null?0:$id];
        if($text('operation')==='create'){
            [$name,$language]=explode(':',$text('template'),2)+[1=>''];$row=$m->template(['template'=>$name,'language'=>$language]);
            if(self::unusable($row,new CampaignTemplate($row))!=='')return ['campaign_template',0];
            return ['campaign_created',$m->createCampaign(ucfirst(str_replace('_',' ',$name)),$name,(string)$row['language'],['no_name'=>'cliente'],$user)];
        }
        if($c===null)return $gone;
        switch($text('operation')){
            case 'save':
                $until=self::moment($text('until'),'Y-m-d');
                $segment=['params'=>$list('params'),'no_name'=>$text('no_name'),'tags_any'=>$list('tags_any'),'tags_none'=>$list('tags_none')]+($until===null?[]:['until'=>$until+86399]);
                return $m->update($id,sanitize_text_field($text('name')),$segment,self::moment($text('scheduled'),'Y-m-d\TH:i'))?['campaign_saved',$id]:$gone;
            case 'confirm':
                if($c['status']!=='draft')return $gone;
                if(!$store->config->campaignsAllowed())return ['campaign_off',$id];
                if($text('understood')!=='1')return ['campaign_unconfirmed',$id];
                if(!hash_equals(Marketing::revision($c,$m->template($c)),$text('revision')))return ['campaign_changed',$id];
                $people=$m->audience($c['segment'],(int)$c['scheduled_at'])['in'];
                if(self::problems($m,$c,$store->clock->now(),$people)!==[])return ['campaign_incomplete',$id];
                if($people!==absint($text('expected')))return ['campaign_audience',$id];
                return $m->approve($id,$user,$text('revision'),$people)?['campaign_confirmed',$id]:['campaign_changed',$id];
            case 'stop':return $m->stop($id,$user)?['campaign_stopped',$id]:$gone;
            case 'duplicate':return ['campaign_duplicated',$m->createCampaign(mb_substr((string)$c['name'],0,110).' (copia)',(string)$c['template'],(string)$c['language'],array_diff_key($c['segment'],['until'=>1]),$user)];
            case 'delete':return $m->delete($id)?['campaign_deleted',0]:$gone;
        }
        return $gone;
    }

    /** What a date field sends, read in Bogotá; anything else counts as empty. */
    private static function moment(string $typed,string $format): ?int
    {
        $at=\DateTimeImmutable::createFromFormat('!'.$format,$typed,new \DateTimeZone('America/Bogota'));
        return $at!==false&&$at->format($format)===$typed?$at->getTimestamp():null;
    }
}

<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;
use Bakata\Core\Intelligence\AdminCharts;

/**
 * HTML of the WhatsApp operator screens. Every dynamic value is escaped here.
 * Never prints a full phone, Meta's internal user id, secrets or queue payloads.
 */
final class AdminViews
{
    /** Delivery states WhatsApp shows as ticks alone; every other state stays in words. */
    private const TICKS=['sent','delivered','read'];
    /** view => [label, icon] */
    public const TABS=['bandeja'=>['Chats','inbox'],'automatizaciones'=>['Automatizaciones','bolt'],'campanas'=>['Campañas','megaphone'],'respuestas'=>['Respuestas frecuentes','book'],
        'plantillas'=>['Plantillas','template'],'estado'=>['Estado y conexión','plug'],'ajustes'=>['Ajustes','gear']];
    private const ICONS=['inbox'=>'M3 13l2.5-8h9L17 13v3H3zM3 13h4l1 2h4l1-2h4','bolt'=>'M11 2L4 11h5l-1 7 7-9h-5z','megaphone'=>'M3 8v4h3l7 4V4L6 8zM16 7.5a4 4 0 010 5M6 12l1 5h2','book'=>'M4 4h5a2 2 0 012 2v11a2 2 0 00-2-2H4zM18 4h-5a2 2 0 00-2 2',
        'template'=>'M4 3h12v14H4zM7 7h6M7 10h6M7 13h3','plug'=>'M7 3v4M13 3v4M5 7h10v3a5 5 0 01-10 0zM10 15v3','gear'=>'M10 7a3 3 0 100 6 3 3 0 000-6zM10 2v2M10 16v2M2 10h2M16 10h2M4.3 4.3l1.4 1.4M14.3 14.3l1.4 1.4M4.3 15.7l1.4-1.4M14.3 5.7l1.4-1.4',
        'message'=>'M3 4h14v9H9l-4 4v-4H3z','spark'=>'M10 2l1.8 5.2L17 9l-5.2 1.8L10 16l-1.8-5.2L3 9l5.2-1.8z','clock'=>'M10 3a7 7 0 100 14 7 7 0 000-14zM10 6v4l3 2','tag'=>'M3 3h6l8 8-6 6-8-8zM6.5 6.5h.01',
        'truck'=>'M2 5h9v9H2zM11 8h4l3 3v3h-7M5.5 14a1.5 1.5 0 100 3 1.5 1.5 0 000-3zM14.5 14a1.5 1.5 0 100 3 1.5 1.5 0 000-3z','order'=>'M3 6l7-3 7 3v8l-7 3-7-3zM3 6l7 3 7-3M10 9v8','split'=>'M10 3v5M10 8l-5 5v4M10 8l5 5v4','pause'=>'M7 4v12M13 4v12','reply'=>'M8 5L3 10l5 5M3 10h9a5 5 0 015 5v1','person'=>'M10 4a3 3 0 100 6 3 3 0 000-6zM4 17a6 6 0 0112 0',
        'check'=>'M4 10l4 4 8-8','checks'=>'M2 10l4 4 7-8M9 13l1 1 8-8','bell'=>'M5 14V9a5 5 0 0110 0v5l1.5 1.5h-13zM8.5 17.5h3','alert'=>'M10 3l8 14H2zM10 8v4M10 14.5h.01','search'=>'M9 3a6 6 0 100 12A6 6 0 009 3zM13.5 13.5L17 17',
        'back'=>'M12 4l-6 6 6 6','send'=>'M3 10l14-7-5 14-3-6z','x'=>'M5 5l10 10M15 5L5 15','plus'=>'M10 4v12M4 10h12','minus'=>'M4 10h12','trash'=>'M4 6h12M8 6V4h4v2M6 6l1 11h6l1-11','play'=>'M6 4l10 6-10 6z','copy'=>'M7 7h9v10H7zM4 13V3h9',
        'filter'=>'M3 5h14M6 10h8M9 15h2','fit'=>'M4 8V4h4M12 4h4v4M16 12v4h-4M8 16H4v-4','undo'=>'M7 5L3 9l4 4M3 9h9a4 4 0 010 8H9'];

    public static function sprite(): string
    {
        $out='<svg class="bk-wa-sprite" aria-hidden="true" focusable="false">';
        foreach(self::ICONS as $name=>$path)$out.='<symbol id="wa-i-'.$name.'" viewBox="0 0 20 20"><path d="'.$path.'"/></symbol>';
        return $out.'</svg>';
    }

    public static function icon(string $name): string
    { return '<svg class="bk-wa-icon" aria-hidden="true" focusable="false"><use href="#wa-i-'.esc_attr($name).'"/></svg>'; }

    /** @param array<string,scalar|null> $args empty values are left out */
    public static function url(array $args=[]): string
    { return admin_url('admin.php?'.http_build_query(['page'=>Admin::SLUG]+array_filter($args,static fn($v,$k):bool=>$v!==''&&$v!==null&&$v!==0&&!($k==='view'&&$v==='bandeja'),ARRAY_FILTER_USE_BOTH))); }

    /** Opens a POST form for one admin action, with its nonce. The caller closes it. */
    public static function form(string $action,array $hidden=[],string $class='',string $extra=''): string
    {
        $out='<form method="post" action="'.esc_url(admin_url('admin-post.php')).'"'.($class!==''?' class="'.esc_attr($class).'"':'').$extra.'>'.wp_nonce_field('bcc_'.$action,'_wpnonce',true,false)
            .'<input type="hidden" name="action" value="bakata_bcc_'.esc_attr($action).'"/>';
        foreach($hidden as $name=>$value)$out.='<input type="hidden" name="'.esc_attr($name).'" value="'.esc_attr((string)$value).'"/>';
        return $out;
    }

    private static function button(string $label,string $class='button',string $icon='',string $extra=''): string
    { return '<button type="submit" class="'.esc_attr($class).'"'.$extra.'>'.($icon!==''?self::icon($icon):'').'<span>'.esc_html($label).'</span></button>'; }

    public static function tabs(string $current,array $badges): string
    {
        $out='<nav class="bk-wa-tabs" aria-label="Secciones de WhatsApp">';
        foreach(self::TABS as $view=>[$label,$icon]){
            $count=(int)($badges[$view]??0);
            $out.='<a href="'.esc_url(self::url(['view'=>$view])).'"'.($view===$current?' aria-current="page"':'').' data-wa-tab="'.esc_attr($view).'">'.self::icon($icon).'<span>'.esc_html($label).'</span>'
                .'<b class="bk-wa-count"'.($count===0?' hidden':'').'>'.$count.'</b></a>';
        }
        return $out.'</nav>';
    }

    /** The shared Intelligence page header, with the WhatsApp sections as its tabs. */
    public static function shell(string $view,string $status,array $badges): string
    {
        return AdminCharts::header('WhatsApp','Atiende a tus clientes, supervisa la IA y automatiza lo repetitivo.',$status,self::tabs($view,$badges));
    }

    // ---------------------------------------------------------------- Chats

    /** @param array{segment:string,status:string,mode:string,tag:string,q:string,n:int,desde:string} $filters */
    public static function inbox(Store $store,Config $config,array $filters,int $chatId,int $userId,?int $before): string
    {
        $inbox=new Inbox($store);$p=Presenter::fromConfig($config,$store->clock->now());$operators=self::operators();
        $counts=$inbox->counts($userId);$list=$inbox->rows($filters,$userId,$filters['n']?:Inbox::PAGE,$filters['desde']?:null);
        $rows=self::rows($list,$filters,$chatId,$p,$operators,$counts['all']>0);
        $chat=$chatId>0?self::chat($store,$config,$chatId,$filters,$before):self::welcome($counts,$inbox->mostUrgent(),$filters);
        return '<div class="bk-wa-inbox bk-bcc-workspace'.($chatId>0?' has-detail':'').'" data-wa-inbox data-ajax="'.esc_url(admin_url('admin-ajax.php')).'" data-nonce="'.esc_attr(function_exists('wp_create_nonce')?wp_create_nonce('bcc_live'):'').'" data-chat="'.$chatId.'"'
            .' data-query="'.esc_attr(http_build_query($filters)).'" data-rows-sig="'.md5($rows).'">'
            .'<section class="bk-wa-list" id="bk-bcc-inbox" aria-label="Lista de chats">'.self::filters($filters,$counts).'<div class="bk-wa-rows" data-wa-rows>'.$rows.'</div></section>'.$chat.'</div>'
            .'<p class="screen-reader-text" role="status" aria-live="polite" data-wa-say></p>';
    }

    private static function filters(array $f,array $counts): string
    {
        $advanced=count(array_filter([$f['mode'],$f['status'],$f['tag']]));$out='<form method="get" action="'.esc_url(admin_url('admin.php')).'" class="bk-wa-search" role="search"><input type="hidden" name="page" value="'.esc_attr(Admin::SLUG).'"/><h2 class="bk-wa-search__title">Chats</h2>'
            .($f['segment']!==''?'<input type="hidden" name="segment" value="'.esc_attr($f['segment']).'"/>':'')
            .'<div class="bk-wa-search__box">'.self::icon('search').'<label class="screen-reader-text" for="wa-q">Buscar chats por nombre, mensaje, etiqueta o últimos 4 dígitos</label>'
            .'<input id="wa-q" type="search" name="q" value="'.esc_attr($f['q']).'" maxlength="80" placeholder="Buscar chats"/></div>'
            .'<details class="bk-wa-filters"><summary>'.self::icon('filter').'<span>Filtros'.($advanced>0?' ('.$advanced.')':'').'</span></summary><div class="bk-wa-filters__body">'
            .'<label>Lo atiende '.self::select('mode',['' =>'Cualquiera','ai'=>'IA','human'=>'Una persona','paused'=>'Pausado'],$f['mode']).'</label><label>Estado '.self::select('status',['' =>'Abiertos','closed'=>'Cerrados'],$f['status']).'</label>'
            .'<label>Etiqueta <input type="text" name="tag" value="'.esc_attr($f['tag']).'" maxlength="40"/></label><div class="bk-wa-filters__actions">'.self::button('Aplicar','button button-primary').'<a class="button" href="'.esc_url(self::url()).'">Limpiar</a></div></div></details></form>'.self::activeFilters($f)
            .'<nav class="bk-wa-segments" aria-label="Filtros rápidos">';
        foreach([''=>['Todos','all'],'waiting'=>['Por responder','waiting'],'unread'=>['Sin leer','unread'],'mine'=>['A mi cargo','mine'],'ai'=>['Con la IA','ai']] as $segment=>[$label,$key])
            $out.='<a href="'.esc_url(self::url(['segment'=>$segment])).'"'.($f['segment']===$segment&&$f['q']===''&&$advanced===0?' aria-current="true"':'').' class="is-'.$key.'">'.esc_html($label).' <b data-wa-count="'.$key.'">'.(int)$counts[$key].'</b></a>';
        return $out.'</nav>';
    }

    /** What is narrowing the list right now, in words, and the way to remove it. */
    private static function activeFilters(array $f): string
    {
        $words=array_filter([$f['q']!==''?'«'.$f['q'].'»':'',['ai'=>'los atiende la IA','human'=>'los atiende una persona','paused'=>'en pausa'][$f['mode']]??'',$f['status']==='closed'?'cerrados':'',$f['tag']!==''?'etiqueta '.$f['tag']:'']);
        return $words===[]?'':'<p class="bk-wa-active"><span>'.esc_html('Mostrando: '.implode(', ',$words)).'</span> <a href="'.esc_url(self::url(['segment'=>$f['segment']])).'">Quitar</a></p>';
    }

    private static function select(string $name,array $options,string $current,string $extra=''): string
    {
        $out='<select name="'.esc_attr($name).'"'.$extra.'>';
        foreach($options as $value=>$label)$out.='<option value="'.esc_attr((string)$value).'"'.selected((string)$value,$current,false).'>'.esc_html((string)$label).'</option>';
        return $out.'</select>';
    }

    public static function rows(array $list,array $filters,int $chatId,Presenter $p,array $operators,bool $any): string
    {
        if($list['rows']===[]){
            $filtered=array_filter(array_intersect_key($filters,array_flip(['segment','status','mode','tag','q'])));
            if($filters['segment']==='waiting'&&count($filtered)===1)return self::blank('check','Estás al día','Ningún cliente espera respuesta en este momento.');
            return $filtered!==[]&&$any?self::blank('search','Ningún chat coincide','Prueba con otra palabra o quita los filtros.','<a class="button" href="'.esc_url(self::url()).'">Ver todos los chats</a>')
                :self::blank('inbox','Todavía no hay chats','Cuando un cliente escriba a tu WhatsApp, aparecerá aquí.','<a class="button" href="'.esc_url(self::url(['view'=>'estado'])).'">Revisar la conexión</a>');
        }
        $go=static fn(array $to,string $label):string=>'<a class="bk-wa-more button" href="'.esc_url(self::url($to+['conversation_id'=>$chatId]+$filters)).'">'.esc_html($label).'</a>';$shown=$filters['n']?:Inbox::PAGE;
        $out=$filters['desde']!==''?$go(['desde'=>'','n'=>0],'Volver a los más recientes'):'';
        foreach($list['rows'] as $row)$out.=self::row($row,$filters,$chatId,$p,$operators);
        return $out.($list['more']?($shown<Inbox::LONGEST?$go(['n'=>$shown+Inbox::PAGE],'Ver más chats'):$go(['desde'=>(string)$list['next'],'n'=>0],'Ver chats anteriores')):'');
    }

    private static function row(array $row,array $filters,int $chatId,Presenter $p,array $operators): string
    {
        $id=(int)$row['id'];$name=(string)$row['name']!==''?(string)$row['name']:'Cliente '.Presenter::identity($row);$unread=(int)$row['unread'];$window=$p->window((int)$row['last_inbound_at']?:null);
        $message=$row['preview'];$who='';$text='Sin mensajes';
        if($message!==null){
            $who=$message['direction']==='in'?'':($message['author']==='human'?'Equipo: ':Presenter::author($message).': ');
            $text=(string)$message['body']!==''?(string)$message['body']:Presenter::media((string)$message['type']);
        }
        $tick='';
        if($message!==null&&$message['direction']!=='in'&&in_array($state=(string)($message['delivery']['state']??''),self::TICKS,true)){
            $delivery=Presenter::delivery($message['delivery'],true);
            $tick='<span class="bk-wa-tick is-'.esc_attr($state).'">'.self::icon($delivery['icon']).'<span class="screen-reader-text">'.esc_html($delivery['label']).': </span></span>';
        }
        $chips='';
        if($row['waiting'])$chips.='<span class="bk-wa-chip is-waiting'.($window['open']&&$window['tone']==='warning'?' is-urgent':'').'">'.self::icon('clock').'Por responder'.($window['open']?' · '.esc_html(Presenter::duration($window['left'])):' · venció').'</span>';
        elseif(($message['delivery']['state']??'')!==''&&in_array($message['delivery']['state'],['blocked','failed','ambiguous'],true))$chips.='<span class="bk-wa-chip is-error">'.self::icon('alert').'No llegó</span>';
        if($row['draft'])$chips.='<span class="bk-wa-chip is-draft">'.self::icon('spark').'Borrador</span>';
        if($row['status']!=='open')$chips.='<span class="bk-wa-chip">Cerrado</span>';
        if($row['mode']==='human')$chips.='<span class="bk-wa-keeper">'.esc_html($operators[(int)$row['assigned_to']]??'Sin asignar').'</span>';
        $tags=Tags::normalize((string)$row['tags']);
        foreach(array_slice($tags,0,2) as $tag)$chips.='<span class="bk-wa-tag">'.esc_html($tag).'</span>';
        if(count($tags)>2)$chips.='<span class="bk-wa-tag">+'.(count($tags)-2).'</span>';
        return '<a class="bk-bcc-thread'.($unread>0?' is-unread':'').'" data-id="'.$id.'" href="'.esc_url(self::url(['conversation_id'=>$id]+$filters)).'"'.($id===$chatId?' aria-current="page"':'').'>'
            .self::avatar((string)$row['name'],(string)$row['mode']).'<span class="bk-wa-row"><span class="bk-wa-row__top"><strong>'.esc_html($name).'</strong>'
            .'<time datetime="'.esc_attr(gmdate('c',(int)$row['last_message_at'])).'">'.esc_html($p->listTime((int)$row['last_message_at'])).'</time></span>'
            .'<span class="bk-wa-row__text"><span class="bk-wa-row__preview">'.$tick.($who!==''?'<span class="bk-wa-row__who">'.esc_html($who).'</span>':'').esc_html(mb_substr((string)preg_replace('/\s+/u',' ',$text),0,140)).'</span>'
            .($unread>0?'<b class="bk-wa-unread">'.($unread>99?'99+':$unread).'<span class="screen-reader-text"> sin leer</span></b>':'').'</span><span class="bk-wa-row__meta">'.$chips.'</span></span></a>';
    }

    /** Initials plus a small mark for who attends the chat: the AI, a person or nobody. */
    private static function avatar(string $name,string $mode): string
    {
        $keeper=['ai'=>['spark','Con la IA'],'human'=>['person','Lo atiende una persona'],'paused'=>['pause','En pausa']][$mode]??['alert','Estado desconocido'];
        return '<span class="bk-wa-avatar"><span aria-hidden="true">'.($name!==''?esc_html(Presenter::initials($name)):self::icon('person')).'</span><span class="bk-wa-avatar__mode is-'.esc_attr($mode).'" title="'.esc_attr($keeper[1]).'">'.self::icon($keeper[0]).'<span class="screen-reader-text">'.esc_html($keeper[1]).'</span></span></span>';
    }

    private static function blank(string $icon,string $title,string $text,string $action=''): string
    { return '<div class="bk-wa-blank"><span>'.self::icon($icon).'</span><strong>'.esc_html($title).'</strong><p>'.esc_html($text).'</p>'.$action.'</div>'; }

    private static function welcome(array $counts,?int $urgent,array $filters): string
    {
        $waiting=$counts['waiting'];
        $title=$waiting===0?'Estás al día':($waiting===1?'1 cliente espera respuesta':$waiting.' clientes esperan respuesta');
        return '<section class="bk-wa-chat is-empty" aria-label="Ningún chat abierto">'.self::blank($waiting>0?'clock':'check',$title,$waiting>0?'Empieza por el que tiene menos tiempo: después de 24 horas WhatsApp ya no permite responderle con texto.':'Elige un chat de la lista para leerlo.',
            $urgent!==null&&$waiting>0?'<a class="button button-primary button-hero" href="'.esc_url(self::url(['conversation_id'=>$urgent]+$filters)).'">Abrir el más urgente</a>':'').'</section>';
    }

    public static function chat(Store $store,Config $config,int $id,array $filters,?int $before=null): string
    {
        $conversation=$store->conversationById($id);$contact=$conversation===null?null:$store->contactById((int)$conversation['contact_id']);
        if($conversation===null||$contact===null)return '<section class="bk-wa-chat is-empty" aria-label="Chat no encontrado">'.self::blank('alert','Este chat ya no existe','Es posible que se hayan borrado los datos del cliente.','<a class="button" href="'.esc_url(self::url()).'">Volver a los chats</a>').'</section>';
        $p=Presenter::fromConfig($config,$store->clock->now());$operators=self::operators();$name=(string)$contact['name']!==''?(string)$contact['name']:'Cliente '.Presenter::identity($contact);
        $mode=(string)$conversation['mode'];$state=Admin::modePresentation($mode);$open=$conversation['status']==='open';$back=['wa_filters'=>http_build_query($filters)];
        $keeper=match($mode){'human'=>(int)$conversation['assigned_to']===0&&($why=(new Inbox($store))->waitsFor($id))!==''?'Espera a una persona: '.$why:'Lo atiende: '.($operators[(int)$conversation['assigned_to']]??'sin asignar'),'ai'=>Admin::aiAnswers($config)?'Lo atiende la IA':'Nadie lo atiende: la IA solo prepara borradores','paused'=>'Chat pausado: nadie responde',default=>$state['description']};
        $act=static fn(string $target,string $label,string $class,string $icon):string=>self::form('mode',['conversation_id'=>$id,'mode'=>$target]+$back).self::button($label,$class,$icon,' title="'.esc_attr($label).'"').'</form>';
        $actions='';
        if($open){
            if($mode!=='human')$actions.=$act('human','Tomar chat','button button-primary','person');
            if($mode!=='ai')$actions.=$act('ai','Devolver a la IA','button','spark');
            if($mode!=='paused')$actions.=$act('paused','Pausar','button','pause');
            $actions.=self::form('close',['conversation_id'=>$id]+$back,'',' data-wa-confirm="¿Cerrar este chat? Si el cliente vuelve a escribir, se abre uno nuevo."').self::button('Cerrar chat','button','check',' title="Cerrar chat"').'</form>';
        }
        $thread=(new Inbox($store))->thread($id,Inbox::PAGE,$before);$window=$p->window((int)$contact['last_inbound_at']?:null);
        $messages=self::messages($thread,$p,$config->liveSendAllowed(),$id,$filters,$before!==null);
        $ids=array_column($thread['messages'],'id');
        return '<section class="bk-wa-chat bk-bcc-detail" id="wa-chat" tabindex="-1" aria-label="Chat con '.esc_attr($name).'" data-wa-chat data-mode="'.esc_attr($mode).'" data-window="'.($open&&$window['open']?'open':'closed').'" data-unread="'.(int)$conversation['unread'].'" data-last="'.(int)($ids===[]?0:max($ids)).'" data-thread-sig="'.md5($messages).'"'.($before!==null?' data-history':'').'>'
            .'<header class="bk-wa-chat__head"><a class="bk-wa-back" href="'.esc_url(self::url($filters)).'">'.self::icon('back').'<span>Chats</span></a>'.self::avatar((string)$contact['name'],$mode)
            .'<div class="bk-wa-chat__who"><h2>'.esc_html($name).'</h2><p>'.esc_html(((string)$contact['name']!==''?Presenter::identity($contact).' · ':'').$keeper).'</p></div><div class="bk-wa-actions">'.$actions.'<a class="button bk-wa-info" href="#wa-contact" title="Datos del cliente">'.self::icon('person').'<span>Datos del cliente</span></a></div></header>'
            .Admin::notice(['reply_sent','reply_invalid','reply_not_in_human_mode','reply_closed','reply_outside_service_window','reply_gone','reply_file_too_big','reply_image_too_large','reply_video_too_large','reply_unsupported_type','reply_damaged_file','reply_empty_file','reply_caption_too_long','reply_caption_invalid','reply_upload_partial','reply_upload_failed','reply_no_space','reply_storage_failed','taken','released','paused','closed','tagged','tag_invalid','assigned','assign_invalid','released_drafts'])
            .'<div class="bk-bcc-history" role="log" aria-label="Historial de mensajes" tabindex="0" data-wa-thread>'.$messages.($before!==null?'<p class="bk-wa-older" data-wa-recent><a class="button" href="'.esc_url(self::url(['conversation_id'=>$id]+$filters)).'">Volver a los mensajes recientes</a></p>':'').'</div><button type="button" class="bk-wa-jump button" data-wa-jump hidden>'.self::icon('back').'<span>Mensajes nuevos</span></button>'
            .'<div class="bk-wa-foot"><p class="bk-wa-window is-'.esc_attr($open?$window['tone']:'muted').'" data-wa-window>'.self::icon($window['open']&&$open?'clock':'alert').'<span>'.esc_html($open?$window['text']:'Este chat está cerrado. Si el cliente vuelve a escribir, se abre uno nuevo.').'</span></p>'
            .($open&&$window['open']&&$mode==='human'?self::replyForm($conversation,$id,$config->liveSendAllowed(),$filters,(int)($ids===[]?0:max($ids))):($open&&$mode!=='human'?'<p class="bk-wa-hint">'.esc_html($window['open']?'Toma el chat para responder.':'Toma el chat si quieres hacerte cargo.').'</p>':'')).'</div></section>'
            .self::contact($store,$config,$conversation,$contact,$p,$operators,$name,$back);
    }

    /** @param array{messages:list<array>,older:bool} $thread */
    public static function messages(array $thread,Presenter $p,bool $live,int $id,array $filters,bool $history=false): string
    {
        // An album is only announced by this row; its files arrive as their own messages.
        $shown=array_filter($thread['messages'],static fn(array $m):bool=>$m['type']!=='album');
        if($shown===[]&&!$thread['older'])return '<p class="bk-wa-nothing">Todavía no hay mensajes en este chat.</p>';
        $out=$thread['older']?'<p class="bk-wa-older"><a class="button" href="'.esc_url(self::url(['conversation_id'=>$id,'before'=>(int)$thread['messages'][0]['id']]+$filters)).'">Ver mensajes anteriores</a></p>':'';
        $day='';$previous='';
        foreach($shown as $message){
            $at=(int)$message['created_at'];$label=$p->day($at);
            if($label!==$day){$out.='<h3 class="bk-wa-day"><span>'.esc_html($label).'</span></h3>';$day=$label;$previous='';}
            $in=$message['direction']==='in';$author=Presenter::author($message);$delivery=$message['delivery']===null?null:Presenter::delivery($message['delivery'],$live);$draft=($message['delivery']['state']??'')==='draft';
            $kind=$in?'in':match((string)$message['author']){'agent'=>'ai','workflow','campaign'=>'auto',default=>'team'};
            $body=(string)$message['body']!==''?'<p class="bk-wa-message__body">'.esc_html((string)$message['body']).'</p>':'';
            // The team sends photos and videos only from here; from the phone, anything. Both are shown like the received ones.
            if($message['type']==='revoked')$body='<p class="bk-wa-message__media">'.esc_html(Presenter::media('revoked')).'</p>';
            elseif(in_array($message['type'],$in||$message['author']==='phone'?MediaLibrary::TYPES:['image','video'],true))$body=self::file($message).$body;
            elseif($message['type']!=='text'&&$message['type']!=='template'&&$message['type']!=='button'&&$message['type']!=='interactive')$body='<p class="bk-wa-message__media">'.esc_html(Presenter::media((string)$message['type'])).'<span> · el panel todavía no muestra archivos</span></p>'.$body;
            $out.='<article class="bk-bcc-message bk-bcc-message--'.($in?'in':'out').' is-'.$kind.($draft?' is-draft':'').($previous===($run=$kind.'|'.$author.($draft?'d':''))?' is-next':'').'" data-id="'.(int)$message['id'].'">'
                .'<p class="bk-wa-message__who'.($in?' screen-reader-text':'').'">'.($draft?self::icon('spark'):'').esc_html($draft?'Borrador de la IA · no enviado':$author).'</p>'.$body
                .'<p class="bk-wa-message__foot"><time datetime="'.esc_attr(gmdate('c',$at)).'">'.esc_html($p->time($at)).'</time>'
                .(!empty($message['edited'])&&$message['type']!=='revoked'?'<span>Editado</span>':'')
                .($delivery!==null&&!$draft?self::state($delivery,(string)($message['delivery']['state']??'')):'').'</p>'
                .($draft&&!$history?'<button type="button" class="button button-small bk-wa-js" data-wa-draft="'.esc_attr((string)$message['body']).'">Usar como respuesta</button>':'').'</article>';
            $previous=$run;
        }
        return $out;
    }

    private static function state(array $delivery,string $state): string
    {
        $words=esc_html($delivery['label'].($delivery['detail']!==''?': '.$delivery['detail']:''));$tick=in_array($state,self::TICKS,true);
        return '<span class="bk-wa-state is-'.esc_attr($delivery['tone']).($tick?' is-tick" title="'.esc_attr($delivery['label']):'').'">'.self::icon($delivery['icon']).($tick?'<span class="screen-reader-text">'.$words.'</span>':$words).'</span>';
    }

    /** A file of the chat, received or sent: shown, played or downloaded from the local copy, or why it cannot be. */
    private static function file(array $message): string
    {
        $type=(string)$message['type'];$label='<p class="bk-wa-message__media">'.esc_html(Presenter::media($type)).'</p>';
        if($message['media_status']!=='stored')return $label.'<p class="bk-wa-media__state">'.esc_html(match($message['media_status']){
            'pending'=>(int)$message['media_attempts']>0?'Todavía no se ha podido descargar. Se vuelve a intentar solo.':'Descargando el archivo. Aparecerá aquí en un momento.',
            'too_large'=>'El archivo pesa más de 16 MB y no se guardó.',
            'no_space'=>'No se ha podido guardar: no hay espacio para más archivos.',
            default=>'El archivo no está disponible.',
        }).'</p>';
        $url=esc_url(admin_url('admin-post.php?action=bakata_bcc_media&id='.(int)$message['id'].'&_wpnonce='.(function_exists('wp_create_nonce')?wp_create_nonce('bcc_media'):'')));
        $inline=MediaLibrary::presentation($type,(string)$message['media_mime'])['inline'];
        $name=['image'=>'imagen','audio'=>'audio','video'=>'video','document'=>'documento','sticker'=>'sticker'][$type];
        $download='<a class="bk-wa-media__download" href="'.$url.'" download>Descargar '.$name.'</a>';
        return $label.'<div class="bk-wa-media">'.match($inline?$type:''){
            'image'=>'<a href="'.$url.'" target="_blank" rel="noopener"><img src="'.$url.'" alt="Imagen enviada por '.($message['direction']==='in'?'el cliente':'el equipo').'" loading="lazy"/></a>',
            'audio'=>'<audio controls preload="none" src="'.$url.'"></audio>'.$download,
            'video'=>'<video controls playsinline preload="metadata" src="'.$url.'"></video>'.$download,
            default=>$download,
        }.'</div>';
    }

    /** Only in human mode. The one-time token makes a double click the same message. */
    public static function replyForm(array $conversation,int $id,bool $live=true,array $filters=[],int $lastSeen=0): string
    {
        if(($conversation['mode']??'')!=='human')return '';
        $quick='';
        foreach(FaqCatalog::fromWordPress()->entries() as $entry)$quick.='<li><button type="button" data-wa-insert="'.esc_attr($entry['answer']).'"><strong>'.esc_html($entry['keywords'][0]).'</strong><span>'.esc_html(mb_substr($entry['answer'],0,90)).'</span></button></li>';
        // Action, chat and nonce also travel in the address: PHP drops the whole body of an upload over its limit.
        $address=admin_url('admin-post.php?action=bakata_bcc_reply&conversation_id='.$id.'&_wpnonce='.(function_exists('wp_create_nonce')?wp_create_nonce('bcc_reply'):''));
        $limit=Admin::serverLimit();
        $form=self::form('reply',['conversation_id'=>$id,'submission_id'=>bin2hex(random_bytes(16)),'last_seen'=>$lastSeen,'wa_filters'=>http_build_query($filters)],'bk-wa-composer bk-reply-form',' enctype="multipart/form-data" data-wa-composer');
        return preg_replace('/ action="[^"]*"/',' action="'.esc_url($address).'"',$form,1)
            .($live?'':'<p class="bk-wa-window is-warning">'.self::icon('alert').'<span>El envío real está apagado: lo que escribas queda en cola y el cliente no lo recibe. <a href="'.esc_url(self::url(['view'=>'estado'])).'">Ver el estado</a></span></p>')
            .'<div class="bk-wa-preview" data-wa-preview hidden><img data-wa-thumb alt="" hidden/><small class="bk-wa-attach__picked" role="status" data-wa-picked></small>'
            .'<button type="button" class="button" data-wa-drop>'.self::icon('x').'<span>Quitar</span></button></div>'
            .'<div class="bk-wa-composer__bar">'
            // A native disclosure: without JavaScript the file is still chosen here and sent with the form.
            .'<details class="bk-wa-plus" data-wa-plus><summary aria-label="Adjuntar foto o video" title="Adjuntar foto o video">'.self::icon('plus').'</summary>'
            .'<div class="bk-wa-attach"><label for="wa-file">Foto o video (opcional)</label><input id="wa-file" type="file" name="attachment" accept="image/jpeg,image/png,video/mp4" aria-describedby="wa-file-help" data-max-image="'.Operator::MAX_IMAGE.'" data-max-video="'.Operator::MAX_VIDEO.'" data-max-server="'.$limit.'" data-max-caption="'.Operator::MAX_CAPTION.'"/>'
            .'<small id="wa-file-help">JPG o PNG hasta 5 MB, o video MP4 hasta 16 MB (MOV y HEIC del iPhone no). El texto del mensaje va con el archivo, hasta 1.024 caracteres.</small>'
            .($limit>0?'<small class="bk-wa-attach__limit">El servidor hoy solo acepta archivos de hasta '.esc_html(Admin::megabytes($limit)).'.</small>':'')
            .'</div></details>'
            .($quick!==''?'<details class="bk-wa-quick bk-wa-js" data-wa-quick><summary title="Respuestas frecuentes">'.self::icon('book').'<span class="screen-reader-text">Respuestas frecuentes</span></summary><ul>'.$quick.'</ul></details>':'')
            .'<label class="screen-reader-text" for="wa-body">Tu respuesta</label><textarea id="wa-body" name="body" rows="1" maxlength="'.Operator::MAX_TEXT.'" placeholder="Escribe un mensaje"></textarea>'
            .self::button('Enviar','button button-primary bk-wa-send','send',' title="Enviar"').'</div>'
            .'<p class="bk-wa-composer__meta"><span class="bk-wa-counter" data-wa-counter hidden></span><span class="bk-wa-keys bk-wa-js">Ctrl + Enter para enviar</span></p></form>';
    }

    private static function contact(Store $store,Config $config,array $conversation,array $contact,Presenter $p,array $operators,string $name,array $back): string
    {
        $id=(int)$conversation['id'];$contactId=(int)$contact['id'];$policy=new Policy($store,$config,$store->clock);$tags=Tags::normalize((string)($contact['tags']??''));$last=(int)($contact['last_inbound_at']??0);
        $ads=$policy->isSuppressed($contact,'marketing')?'Pidió no recibirla':($policy->hasConsent($contactId,'marketing')?'Autorizada':'Sin autorización');
        $out='<aside class="bk-wa-contact" id="wa-contact" tabindex="-1" aria-label="Datos del cliente"><div class="bk-wa-contact__head"><h2>Datos del cliente</h2><a class="bk-wa-contact__close" href="#wa-chat">'.self::icon('x').'<span class="screen-reader-text">Cerrar los datos del cliente</span></a></div><dl>';
        foreach(['Teléfono'=>Presenter::identity($contact),'Escribió por última vez'=>$last>0?ucfirst($p->moment($last)):'Todavía no escribe','Primer contacto'=>$p->day((int)$contact['created_at']),'Publicidad'=>$ads,'Chat'=>'#'.$id] as $label=>$value)$out.='<div><dt>'.esc_html($label).'</dt><dd>'.esc_html($value).'</dd></div>';
        $out.='</dl>';
        $options=['0'=>'Sin asignar'];foreach($operators as $operator=>$label)$options[(string)$operator]=$label;
        $out.='<h3>A cargo de</h3>'.self::form('assign',['conversation_id'=>$id]+$back,'bk-wa-inline').'<label class="screen-reader-text" for="wa-assign">A cargo de</label>'.self::select('assigned_to',$options,(string)(int)$conversation['assigned_to'],' id="wa-assign"').self::button('Asignar').'</form>'
            .($conversation['mode']!=='human'?'<p class="bk-wa-note">Al asignarlo, el chat pasa de la IA a esa persona.</p>':'').'<h3>Etiquetas</h3>';
        if($tags!==[]){
            $out.='<ul class="bk-wa-tags">';
            foreach($tags as $tag)$out.='<li>'.self::form('tag',['contact_id'=>$contactId,'conversation_id'=>$id,'tag'=>$tag,'operation'=>'remove']+$back).'<span>'.esc_html($tag).'</span><button type="submit" aria-label="Quitar la etiqueta '.esc_attr($tag).'">'.self::icon('x').'</button></form></li>';
            $out.='</ul>';
        }
        return $out.self::form('tag',['contact_id'=>$contactId,'conversation_id'=>$id,'operation'=>'add']+$back,'bk-wa-inline').'<label class="screen-reader-text" for="wa-tag">Etiqueta nueva</label><input id="wa-tag" type="text" name="tag" maxlength="40" required placeholder="Nueva etiqueta"/>'.self::button('Agregar').'</form>'
            .'<details class="bk-wa-danger"><summary>Borrar los datos de este cliente</summary>'.self::erase($contactId,$name).'</details></aside>';
    }

    /** Irreversible: the server also requires the confirmation box. */
    private static function erase(int $contactId,string $name): string
    {
        return self::form('erase',$contactId>0?['contact_id'=>$contactId]:[],'bk-wa-stack').($contactId>0?'<p>Se borran para siempre los mensajes, el nombre y el teléfono de <strong>'.esc_html($name).'</strong>. No se puede deshacer.</p>'
            :'<label>Número del contacto <input type="number" name="contact_id" min="1" required/></label><p>Se borran para siempre sus mensajes, su nombre y su teléfono. No se puede deshacer.</p>')
            .'<label class="bk-wa-check"><input type="checkbox" name="confirm_erase" value="1" required/> <span>Entiendo que no se puede recuperar</span></label>'.self::button('Borrar los datos','button bk-wa-delete','trash').'</form>';
    }

    /** @return array<int,string> people who can attend chats */
    public static function operators(): array
    {
        static $operators=null;
        if($operators!==null)return $operators;
        $operators=[];foreach(get_users(['role__in'=>['administrator','shop_manager'],'fields'=>['ID','display_name'],'number'=>200]) as $user)$operators[(int)$user->ID]=(string)$user->display_name;
        return $operators;
    }

    // ---------------------------------------------------------------- Frequent answers

    public static function faq(): string
    {
        $entries=FaqCatalog::fromWordPress()->entries();$rows='';
        $row=static function(string|int $i,array $e):string{
            return '<li class="bk-wa-faq"><input type="hidden" name="faq_rows['.$i.'][id]" value="'.esc_attr($e['id']).'"/><label>Palabras del cliente <input type="text" name="faq_rows['.$i.'][keywords]" value="'.esc_attr(implode(', ',$e['keywords'])).'" placeholder="horario, atienden, abierto"/></label>'
                .'<label>Respuesta <textarea name="faq_rows['.$i.'][answer]" rows="3" maxlength="1000" placeholder="Atendemos de lunes a viernes…">'.esc_textarea($e['answer']).'</textarea></label><button type="button" class="button bk-wa-remove bk-wa-js" data-wa-remove>'.self::icon('trash').'<span>Quitar</span></button></li>';
        };
        foreach($entries as $i=>$entry)$rows.=$row($i,$entry);
        $blank=['id'=>'','keywords'=>[],'answer'=>''];
        return '<section class="bk-card bk-wa-page" id="bk-bcc-faq"><h2>Respuestas frecuentes</h2><p class="bk-muted">Si el mensaje de un cliente contiene alguna de las palabras, la IA responde con este texto, tal como lo escribes. Si también pregunta por un producto o un pedido, agrega esos datos. Puedes insertarlas con un clic al responder un chat.</p>'.Admin::notice(['faq_saved','faq_partial'])
            .self::form('faq',[],'bk-wa-stack',' data-wa-faq').'<ol class="bk-wa-faqs" data-wa-rowlist>'.$rows.$row(count($entries),$blank).'</ol><template data-wa-rowtemplate>'.$row('__i__',$blank).'</template>'
            .'<div class="bk-wa-savebar"><button type="button" class="button bk-wa-js" data-wa-add>'.self::icon('plus').'<span>Agregar otra</span></button>'.self::button('Guardar respuestas','button button-primary').'<span class="bk-wa-note">Hasta '.FaqCatalog::MAX_ENTRIES.' respuestas. Las filas vacías no se guardan.</span></div></form></section>';
    }

    // ---------------------------------------------------------------- Templates

    public static function templates(Store $store,Config $config): string
    {
        $allowed=TemplateAllowlist::fromWordPress()->entries();$p=Presenter::fromConfig($config,$store->clock->now());$body='';$known=[];
        $rows=$store->db->all('SELECT name,language,category,status,quality,synced_at FROM '.$store->db->table('templates').' ORDER BY name,language LIMIT 500');$synced=$rows===[]?0:max(array_map(static fn(array $r):int=>(int)$r['synced_at'],$rows));
        foreach($rows as $row){
            $key=mb_strtolower($row['name'].':'.$row['language']);$known[]=$key;$state=Presenter::templateStatus((string)$row['status']);
            $body.='<tr><td><label class="bk-wa-check"><input type="checkbox" name="allowed[]" value="'.esc_attr($key).'"'.(in_array($key,$allowed,true)?' checked':'').'/> <strong>'.esc_html((string)$row['name']).'</strong></label></td><td>'.esc_html((string)$row['language']).'</td><td>'.esc_html(Presenter::templateCategory((string)$row['category'])).'</td><td>'
                .AdminCharts::badge($state['label'],$state['tone']).'</td><td>'.esc_html(Presenter::templateQuality((string)$row['quality'])).'</td></tr>';
        }
        foreach(array_diff($allowed,$known) as $key)$body.='<tr><td><label class="bk-wa-check"><input type="checkbox" name="allowed[]" value="'.esc_attr($key).'" checked/> <strong>'.esc_html($key).'</strong></label></td><td colspan="4">No aparece en la última sincronización</td></tr>';
        return '<section class="bk-card bk-wa-page" id="bk-bcc-templates"><div class="bk-wa-titlebar"><div><h2>Plantillas</h2><p class="bk-muted">Son los mensajes que Meta aprueba para escribirle a un cliente fuera de las 24 horas. Se crean en el administrador de WhatsApp de Meta.</p></div>'
            .self::form('sync').self::button('Traer de Meta','button').'<span class="bk-wa-note">'.esc_html($synced>0?'Actualizadas '.$p->moment($synced):'Nunca se han traído').'</span></form></div>'.Admin::notice(['templates_synced','sync_failed','sync_kill_switch','templates_saved','templates_none'])
            .self::form('templates',[],'bk-wa-stack',' data-wa-templates').'<fieldset class="bk-wa-choice"><legend>¿Cuáles puede usar la tienda?</legend><label><input type="radio" name="templates_mode" value="all"'.($allowed===[]?' checked':'').'/> <span>Todas las aprobadas</span></label><label><input type="radio" name="templates_mode" value="selected"'.($allowed!==[]?' checked':'').'/> <span>Solo las que marque aquí</span></label></fieldset>'
            .($body===''?self::blank('template','Todavía no hay plantillas','Usa «Traer de Meta» cuando la conexión esté lista.'):'<div class="bk-wa-scroll"><table class="widefat striped"><thead><tr><th scope="col">Plantilla</th><th scope="col">Idioma</th><th scope="col">Uso</th><th scope="col">Estado</th><th scope="col">Calidad</th></tr></thead><tbody>'.$body.'</tbody></table></div>')
            .'<div class="bk-wa-savebar">'.self::button('Guardar','button button-primary').'<span class="bk-wa-note">Desde esta pantalla no se envía ningún mensaje.</span></div></form></section>';
    }

    // ---------------------------------------------------------------- Status

    public static function status(Store $store,Config $config,array $health): string
    {
        $line=static fn(string $label,string $value,string $tone,string $help):string=>'<li><div><strong>'.esc_html($label).'</strong><p>'.esc_html($help).'</p></div>'.AdminCharts::badge($value,$tone).'</li>';$live=$config->liveSendAllowed();
        $n=static fn(string $status):int=>(int)($store->db->one('SELECT COUNT(*) n FROM '.$store->db->table('outbox').' WHERE status=?',[$status])['n']??0);$failed=$n('failed');$queued=$n('queued');$metric=(new Metrics($store))->snapshot($store->clock->now()-86400,$store->clock->now()+1);
        $budget=(int)$config->get('monthly_budget_minor');
        $out='<div class="bk-wa-columns"><section class="bk-card" id="bk-bcc-operations"><h2>Estado del servicio</h2><ul class="bk-wa-status">'
            .$line('Envío real',$live?'Encendido':'Apagado',$live?'success':'warning',$live?'Los mensajes llegan a los clientes.':'Nada sale hacia los clientes. Se enciende en el servidor, no desde esta pantalla.'.($queued>0?' Hay '.$queued.' en cola.':''))
            .$line('Interruptor de emergencia',$config->killSwitch()?'Activo':'Sin activar',$config->killSwitch()?'error':'success',$config->killSwitch()?'Detiene la recepción, las automatizaciones y los envíos.':'Si se activa, todo se detiene.')
            .$line('Protección por fallos seguidos',$health['breaker_open']?'Envíos en pausa':'Normal',$health['breaker_open']?'error':'success',$health['breaker_open']?'Meta falló varias veces seguidas. Se vuelve a intentar solo.':'Pausa los envíos si Meta falla varias veces seguidas.')
            .$line('Mensajes recibidos sin procesar',(string)$health['dead_inbox'],$health['dead_inbox']>0?'error':'success',$health['dead_inbox']>0?'Fallaron varias veces. Pide revisar el servidor.':'Todo lo recibido está en los chats.')
            .$line('Envíos que fallaron',(string)$failed,$failed>0?'warning':'success',$failed>0?'El motivo aparece en cada chat.':'Ninguno.')
            .'</ul></section><section class="bk-card"><h2>Últimas 24 horas</h2>'.AdminCharts::kpis([['label'=>'Mensajes salientes','value'=>(string)$metric['messages'],'hint'=>'en cola o enviados','tone'=>'primary'],['label'=>'Llegaron a Meta','value'=>(string)$metric['sent'],'hint'=>'enviados, entregados o leídos','tone'=>'success'],
                ['label'=>'Costo de Meta','value'=>AdminCharts::money($metric['cost_minor']),'hint'=>$budget>0?'monto mensual: '.AdminCharts::money($budget):'sin monto máximo','tone'=>'accent'],['label'=>'Ventas atribuidas','value'=>AdminCharts::money($metric['revenue_minor']),'hint'=>$metric['conversions'].' pedidos','tone'=>'warning']])
            .'<p class="bk-wa-note">El costo es una estimación con las tarifas configuradas.</p></section></div>'.self::ambiguous($store,$config);
        return $out.self::onboarding($config);
    }

    /** Sends whose outcome is unknown (the worker died mid-send). Payloads and contacts are never shown. */
    public static function ambiguous(Store $store,Config $config): string
    {
        $rows=$store->ambiguousOutbox();$p=Presenter::fromConfig($config,$store->clock->now());$out='<section class="bk-card" id="bk-bcc-ambiguous"><h2>Envíos sin confirmar</h2>'.Admin::notice(['resolved','resolve_failed']);
        if($rows===[])return $out.'<p class="bk-muted">No hay envíos sin confirmar.</p></section>';
        $out.='<p class="bk-muted">La conexión se cortó mientras salían y no sabemos si llegaron. Revísalo en WhatsApp antes de decidir.</p><ul class="bk-wa-pending">';
        foreach($rows as $row){
            $chat=(int)$row['conversation_id'];$out.='<li><div><strong>'.esc_html(['template'=>'Plantilla','image'=>'Foto','video'=>'Video'][$row['kind']]??'Mensaje de texto').' #'.(int)$row['id'].'</strong><p>'.esc_html(ucfirst($p->moment((int)$row['updated_at']))).($chat>0?' · <a href="'.esc_url(self::url(['conversation_id'=>$chat])).'">Abrir el chat</a>':'').'</p></div><div class="bk-wa-actions">';
            foreach(['confirmed_sent'=>['Sí llegó',''],'not_sent'=>['No llegó',''],'resend'=>['Enviar de nuevo',' data-wa-confirm="Si el mensaje sí había llegado, el cliente lo recibirá dos veces. ¿Enviar de nuevo?"']] as $resolution=>[$label,$extra])$out.=self::form('resolve',['outbox_id'=>(int)$row['id'],'resolution'=>$resolution],'',$extra).self::button($label).'</form>';
            $out.='</div></li>';
        }
        return $out.'</ul></section>';
    }

    /** Guided connection checklist; names, counts and URLs only. */
    private static function onboarding(Config $config): string
    {
        $report=(new MetaOnboarding($config,function_exists('rest_url')?rest_url('bakata-bcc/v1/webhook'):''))->report();$done=(int)$report['completed'];$total=(int)$report['total'];
        $out='<section class="bk-card" id="bk-bcc-onboarding"><h2>Conexión con WhatsApp</h2><p class="bk-wa-progress"><progress max="'.$total.'" value="'.$done.'">'.$done.' de '.$total.'</progress><span>'.$done.' de '.$total.' pasos comprobados. Los que se hacen en Meta no se pueden comprobar desde aquí.</span></p><ol class="bk-wa-steps">';
        foreach($report['steps'] as $step)$out.='<li class="'.($step['done']?'is-done':'').'"><div><strong>'.esc_html($step['title']).'</strong><p>'.esc_html($step['detail']).'</p></div>'.AdminCharts::badge($step['done']?'Listo':($step['manual']?'Se hace en Meta':'Pendiente'),$step['done']?'success':($step['manual']?'muted':'warning')).'</li>';
        return $out.'</ol><p class="bk-wa-note">Los valores secretos nunca se muestran en esta pantalla.</p></section>';
    }

    // ---------------------------------------------------------------- Settings

    public static function settings(Config $config): string
    {
        $field=static fn(string $label,string $control,string $help=''):string=>'<label class="bk-wa-field"><span>'.esc_html($label).'</span>'.$control.($help!==''?'<small>'.esc_html($help).'</small>':'').'</label>';
        $input=static fn(string $type,string $name,mixed $value,string $extra=''):string=>'<input type="'.$type.'" name="'.$name.'" value="'.esc_attr((string)$value).'"'.$extra.'/>';$budget=intdiv((int)$config->get('monthly_budget_minor'),100);
        $area=static fn(string $name,string $example):string=>'<textarea name="'.$name.'" rows="3" maxlength="1000" placeholder="'.esc_attr($example).'">'.esc_textarea((string)$config->get($name)).'</textarea>';$empty='Si lo dejas vacío, la IA dice que una persona se lo confirma.';
        return '<div class="bk-wa-page">'.Admin::notice(['settings_saved','erased','erase_unconfirmed']).self::form('settings',[],'bk-card bk-wa-settings').'<h2>Ajustes</h2>'
            .'<fieldset><legend>Horario de atención</legend>'.$field('Días de atención',self::select('attention_window',['colombia'=>'Lunes a sábado, sin festivos','always'=>'Todos los días, a toda hora'],(string)$config->get('attention_window')),'Fuera de horario solo se retrasan los mensajes que inicia la tienda. A quien escribió en las últimas 24 h se le responde siempre.')
            .'<div class="bk-wa-hours">'.$field('Lunes a viernes, desde',$input('time','attention_start',$config->get('attention_start'))).$field('hasta',$input('time','attention_end',$config->get('attention_end'))).$field('Sábado, desde',$input('time','attention_saturday_start',$config->get('attention_saturday_start'))).$field('hasta',$input('time','attention_saturday_end',$config->get('attention_saturday_end'))).'</div></fieldset>'
            .'<fieldset><legend>Quién vende</legend><p class="bk-wa-note">Lo que dice la IA cuando preguntan por el NIT o quién está detrás de la tienda, y lo que dice el texto de privacidad. Solo lo que escribas aquí; si lo dejas vacío, no dice nada de esto. No escribas aquí tu dirección ni tu celular personales.</p>'
            .$field('Nombre o razón social',$input('text','seller_name',$config->get('seller_name'),' maxlength="120" autocomplete="off"'),'Como aparece en el RUT.').$field('NIT',$input('text','seller_nit',$config->get('seller_nit'),' maxlength="18" inputmode="numeric" autocomplete="off" placeholder="900.123.456-7"'),'Con el dígito de verificación. Si no es válido, no se guarda.')
            .$field('Contacto para consultas y reclamos',$input('text','seller_contact',$config->get('seller_contact'),' maxlength="160" autocomplete="off"'),'Un correo o número del negocio, aparte del personal.').'</fieldset>'
            .'<fieldset><legend>Lo que la IA responde</legend><p class="bk-wa-note">Productos, colores, existencias, precios y pedidos los lee de la tienda. Esto otro solo lo sabes tú: escríbelo como se lo dirías al cliente.</p>'
            .$field('Envíos',$area('policy_shipping','Enviamos a todo el país. Bogotá: 1 a 2 días hábiles…'),'Costo, tiempo y ciudades. '.$empty).$field('Pagos',$area('policy_payment','Puedes pagar contra entrega o…'),'Si lo dejas vacío, dice los medios de pago activos en la tienda.')
            .$field('Cambios, devoluciones y garantía',$area('policy_returns','Tienes … días desde que recibes el pedido para…'),'Plazos y condiciones, iguales a los publicados en la tienda. '.$empty).'</fieldset>'
            .'<fieldset><legend>IA</legend>'.$field('Tono de las respuestas',self::select('tone',['neutral'=>'Neutral','friendly'=>'Cercano','formal'=>'Formal'],(string)$config->get('tone')),'Solo cambia si se conecta una IA externa. Hoy no hay ninguna conectada.')
            .$field('Pasar a una persona tras',$input('number','faq_auto_handoff_after',$config->get('faq_auto_handoff_after'),' min="1" max="10"'),'Mensajes seguidos que la IA no entiende.').'</fieldset>'
            .'<fieldset><legend>Gasto y publicidad</legend>'.$field('Monto mensual máximo, en pesos (opcional)',$input('number','monthly_budget_cop',$budget>0?$budget:'',' min="0" step="1" placeholder="Sin máximo"'),'Los mensajes no tienen límite. Si escribes un monto, los envíos se detienen al alcanzarlo.')
            .$field('Días entre mensajes publicitarios al mismo cliente',$input('number','marketing_per_contact_days',$config->get('marketing_per_contact_days'),' min="1" max="90"'),'La Ley 2300 de 2023 permite uno por día como máximo.').'</fieldset>'
            .'<fieldset><legend>Permiso para enviar ofertas</legend><input type="hidden" name="ask_permission" value="0"/><label class="bk-wa-check"><input type="checkbox" name="ask_permission" value="1"'.($config->get('ask_permission')===true?' checked':'').'/> <span>Preguntar a los clientes si quieren recibir ofertas por WhatsApp</span></label><p class="bk-wa-note">'.esc_html(OptIn::status()).'</p></fieldset>'
            .'<fieldset><legend>Datos de Meta</legend>'.$field('Identificador del número (Phone number ID)',$input('text','phone_number_id',$config->get('phone_number_id'),' inputmode="numeric" pattern="[0-9]*"')).$field('Identificador de la cuenta (WABA ID)',$input('text','waba_id',$config->get('waba_id'),' inputmode="numeric" pattern="[0-9]*"')).'</fieldset>'
            .'<fieldset><legend>Privacidad</legend>'.$field('Guardar los mensajes durante, en días',$input('number','retention_days',$config->get('retention_days'),' min="30" max="1825"'),'Después se borran solos. Las fotos, videos y demás archivos de los chats se borran a más tardar a los 180 días.').'</fieldset>'
            .'<div class="bk-wa-savebar">'.self::button('Guardar ajustes','button button-primary').'<span class="bk-wa-note">El envío real, las campañas y la IA externa no se encienden desde aquí.</span></div></form>'
            .'<section class="bk-card" id="bk-bcc-privacy"><h2>Borrar los datos de un cliente</h2><p class="bk-muted">Lo más seguro es hacerlo desde su chat, donde ves de quién se trata. Si llega una solicitud formal, usa Herramientas → Borrar datos personales de WordPress.</p><details class="bk-wa-danger"><summary>Borrar por número de contacto</summary>'.self::erase(0,'').'</details></section></div>';
    }
}

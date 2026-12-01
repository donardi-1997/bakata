<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** Lightweight BCC inbox; reads BCC tables through the repository and never exposes phone plaintext. */
final class Admin
{
    public const SLUG='bakata-bcc-inbox'; public const CAP='manage_woocommerce';
    public static function register(): void { add_action('admin_menu',[self::class,'menu']);add_action('admin_post_bakata_bcc_mode',[self::class,'mode']);add_action('admin_post_bakata_bcc_assign',[self::class,'assign']); }
    public static function menu(): void { add_submenu_page('bakata-intelligence','BCC WhatsApp','BCC WhatsApp',self::CAP,self::SLUG,[self::class,'render']); }
    private static function guard(): void { if(!current_user_can(self::CAP))wp_die('Acceso no autorizado.','', ['response'=>403]); }
    private static function store(): Store { $db=new WpdbDb($GLOBALS['wpdb']);$cfg=Config::fromWordPress();(new Migrator($db))->migrate();return new Store($db,new SystemClock(),$cfg); }
    public static function mode(): void { self::guard();check_admin_referer('bcc_mode');$id=absint($_POST['conversation_id']??0);$mode=sanitize_key($_POST['mode']??'');if($id&&in_array($mode,['ai','human','paused'],true))self::store()->setMode($id,$mode,get_current_user_id(),'wp:'.get_current_user_id());wp_safe_redirect(wp_get_referer()?:admin_url('admin.php?page='.self::SLUG));exit; }
    public static function assign(): void { self::guard();check_admin_referer('bcc_assign');$id=absint($_POST['conversation_id']??0);$assignee=absint($_POST['assigned_to']??0);if($id)self::store()->setMode($id,'human',$assignee?:null,'wp:'.get_current_user_id());wp_safe_redirect(wp_get_referer()?:admin_url('admin.php?page='.self::SLUG));exit; }
    public static function render(): void
    {
        self::guard();$s=self::store();$status=sanitize_key($_GET['status']??'');$mode=sanitize_key($_GET['mode']??'');$q=mb_substr(sanitize_text_field(wp_unslash($_GET['q']??'')),0,80);
        $where=[];$params=[];if(in_array($status,['open','closed'],true)){$where[]='c.status=?';$params[]=$status;}if(in_array($mode,['ai','human','paused'],true)){$where[]='c.mode=?';$params[]=$mode;}
        if($q!==''){$where[]='(c.last_preview LIKE ? OR ct.name LIKE ? OR ct.bsuid LIKE ?)';$params[]='%'.$q.'%';$params[]='%'.$q.'%';$params[]='%'.$q.'%';}
        $sql='SELECT c.*,ct.name contact_name,ct.bsuid contact_bsuid FROM '.$s->db->table('conversations').' c JOIN '.$s->db->table('contacts').' ct ON ct.id=c.contact_id'.($where?' WHERE '.implode(' AND ',$where):'').' ORDER BY c.last_message_at DESC LIMIT 100';
        try{$rows=$s->db->all($sql,$params);$operational=true;}catch(\Throwable){$rows=[];$operational=false;}
        echo '<div class="wrap bk-intel"><div class="bk-intel__header"><div><p class="bk-intel__eyebrow">Bakatá Conversational Commerce</p><h1>BCC WhatsApp</h1><p class="bk-intel__lead">Bandeja de conversaciones, asignación y transferencia IA/humano. No muestra teléfonos completos ni activa envíos.</p></div>'.AdminCharts::badge($operational?'Operativo':'Migración pendiente',$operational?'success':'warning').'</div><hr class="wp-header-end">';
        echo '<form method="get" class="bk-card bk-filters"><input type="hidden" name="page" value="'.esc_attr(self::SLUG).'"/><label>Buscar <input type="search" name="q" value="'.esc_attr($q).'" maxlength="80"/></label><label>Estado <select name="status"><option value="">Todos</option><option value="open"'.selected($status,'open',false).'>Abierta</option><option value="closed"'.selected($status,'closed',false).'>Cerrada</option></select></label><label>Modo <select name="mode"><option value="">Todos</option><option value="ai"'.selected($mode,'ai',false).'>IA</option><option value="human"'.selected($mode,'human',false).'>Humano</option><option value="paused"'.selected($mode,'paused',false).'>Pausada</option></select></label> '.get_submit_button('Filtrar','secondary','',false).'</form>';
        echo '<section class="bk-card"><h2>Bandeja <span class="bk-muted">('.count($rows).')</span></h2><div class="bk-scroll"><table class="widefat striped"><thead><tr><th>Contacto</th><th>Estado</th><th>Modo</th><th>No leídos</th><th>Último mensaje</th><th>Acciones</th></tr></thead><tbody>';
        if(!$rows)echo '<tr><td colspan="6">No hay conversaciones para estos filtros.</td></tr>';
        foreach($rows as $r){$name=$r['contact_name']?:'Contacto sin nombre';$identity=$r['contact_bsuid']?substr((string)$r['contact_bsuid'],0,4).'…':'identidad pendiente';echo '<tr><th scope="row">'.esc_html($name).'<br><small class="bk-muted">'.esc_html($identity).'</small></th><td>'.AdminCharts::badge($r['status']==='open'?'Abierta':'Cerrada',$r['status']==='open'?'success':'muted').'</td><td>'.AdminCharts::badge(ucfirst((string)$r['mode']),$r['mode']==='human'?'accent':($r['mode']==='paused'?'warning':'primary')).'</td><td>'.esc_html((string)$r['unread']).'</td><td>'.esc_html((string)($r['last_preview']??'')).'<br><small>'.esc_html(gmdate('Y-m-d H:i',(int)$r['last_message_at'])).' UTC</small></td><td><form method="post" action="'.esc_url(admin_url('admin-post.php')).'">'.wp_nonce_field('bcc_mode','_wpnonce',true,false).'<input type="hidden" name="action" value="bakata_bcc_mode"/><input type="hidden" name="conversation_id" value="'.(int)$r['id'].'"/><select name="mode"><option value="ai">IA</option><option value="human">Humano</option><option value="paused">Pausada</option></select><button class="button">Guardar</button></form></td></tr>';}
        echo '</tbody></table></div></section></div>';
    }
}

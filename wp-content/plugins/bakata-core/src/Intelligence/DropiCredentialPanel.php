<?php
declare(strict_types=1);

namespace Bakata\Core\Intelligence;

/** Write-only, local credential handoff. No token retrieval or provider transport. */
final class DropiCredentialPanel
{
    public const SLUG = 'bakata-dropi-connection';
    private const ACTION = 'bakata_dropi_credential';
    private const SOCKET = '/run/bakata-credential-broker/credential.sock';
    private const OPTION = 'bakata_research_dropi_store_name';
    private const DEFAULT_STORE = 'bakata.store';
    private const STATUSES = ['saved','configured','missing','exists','store-mismatch','blocked','uncertain'];

    public static function register(): void
    {
        add_action('admin_menu',[self::class,'menu'],20);
        add_action('admin_post_'.self::ACTION,[self::class,'submit']);
    }

    public static function menu(): void
    {
        add_submenu_page(AdminPanel::SLUG,'Conexión Dropi','Conexión Dropi',
            AdminPanel::CAPABILITY,self::SLUG,[self::class,'render']);
    }

    private static function guard(): void
    {
        if (!current_user_can(AdminPanel::CAPABILITY)) {
            wp_die('Acceso no autorizado.', '', ['response'=>403]);
        }
    }

    public static function validStore(mixed $store): bool
    {
        return is_string($store) && preg_match('/\A[A-Za-z0-9](?:[A-Za-z0-9 ._-]{0,62}[A-Za-z0-9])?\z/D',$store)===1;
    }

    public static function validToken(#[\SensitiveParameter] mixed $token): bool
    {
        return is_string($token) && preg_match('/\A[!-~]{1,1000}\z/D',$token)===1;
    }

    public static function safePhpSettings(string $ignoreArgs,string $displayErrors): bool
    {
        return in_array(strtolower($ignoreArgs),['1','on','true'],true)
            && in_array(strtolower($displayErrors),['','0','off','false'],true);
    }

    private static function available(): bool
    {
        clearstatcache(true,self::SOCKET);
        return is_ssl() && self::safePhpSettings((string)ini_get('zend.exception_ignore_args'),(string)ini_get('display_errors'))
            && !is_link(self::SOCKET) && @filetype(self::SOCKET)==='socket'
            && is_writable(self::SOCKET);
    }

    private static function storeName(): string
    {
        $store=get_option(self::OPTION,self::DEFAULT_STORE);
        return self::validStore($store)?$store:self::DEFAULT_STORE;
    }

    /** Public for offline contract tests; the real socket address is never configurable by HTTP. */
    public static function request(string $op,string $store,#[\SensitiveParameter] ?string $token=null,bool $replace=false): array
    {
        if (!self::validStore($store) || !in_array($op,['save','status'],true)
            || ($op==='save' && !self::validToken($token))
            || ($op==='status' && ($token!==null || $replace))) {
            throw new \InvalidArgumentException('Invalid credential request.');
        }
        $message=['schema'=>'bakata-dropi-credential-request-v2','op'=>$op,'store_name'=>$store];
        if ($op==='save') {
            $message+=['token'=>$token,'replace'=>$replace,'request_id'=>bin2hex(random_bytes(16))];
        }
        return $message;
    }

    public static function response(string $raw): string
    {
        if (strlen($raw)>256) throw new \RuntimeException('Invalid broker response.');
        $data=json_decode($raw,true,3,JSON_THROW_ON_ERROR);
        if (!is_array($data) || array_keys($data)!==['schema','status']
            || $data['schema']!=='bakata-dropi-credential-response-v1'
            || !in_array($data['status'],self::STATUSES,true)) {
            throw new \RuntimeException('Invalid broker response.');
        }
        return $data['status'];
    }

    private static function exchange(#[\SensitiveParameter] array $message): string
    {
        if (!self::available()) return 'blocked';
        $socket=@stream_socket_client('unix://'.self::SOCKET,$errno,$error,2,STREAM_CLIENT_CONNECT);
        if (!is_resource($socket)) return 'blocked';
        $frame='';
        try {
            stream_set_timeout($socket,9);
            $frame=json_encode($message,JSON_THROW_ON_ERROR)."\n";
            if (strlen($frame)>4096) return 'blocked';
            for ($i=0,$n=strlen($frame);$i<$n;) {
                $sent=@fwrite($socket,substr($frame,$i));
                if (!is_int($sent) || $sent<1) return 'uncertain';
                $i+=$sent;
            }
            if (!stream_socket_shutdown($socket,STREAM_SHUT_WR)) return 'uncertain';
            $response=@fgets($socket,257);
            if (!is_string($response) || !str_ends_with($response,"\n")
                || (stream_get_meta_data($socket)['timed_out']??false)) return 'uncertain';
            $status=self::response($response);
            if (($message['op']==='status' && !in_array($status,['configured','missing','store-mismatch','blocked','uncertain'],true))
                || ($message['op']==='save' && $status==='configured')) return 'uncertain';
            return $status;
        } catch (\Throwable) {
            return 'uncertain';
        } finally {
            fclose($socket);
            // Best effort; PHP request memory is not a hardware-backed vault.
            if ($frame!=='' && function_exists('sodium_memzero')) sodium_memzero($frame);
        }
    }

    private static function resultKey(): string { return 'bk_dropi_credential_result_'.get_current_user_id(); }

    public static function submit(): void
    {
        self::guard();
        if (($_SERVER['REQUEST_METHOD']??'')!=='POST') wp_die('Método no permitido.','',['response'=>405]);
        check_admin_referer(self::ACTION,'bk_dropi_nonce');
        $token=null;$request=[];
        $status='blocked';
        try {
            $op=$_POST['bk_op']??null;
            $store=$_POST['bk_store']??null;
            $replace=$_POST['bk_replace']??null;
            $raw=$_POST['bk_token']??null;
            unset($_POST['bk_token'],$_REQUEST['bk_token']);
            if (!self::available()) throw new \RuntimeException('Local broker unavailable.');
            if (!is_string($op) || !self::validStore($store)
                || ($replace!==null && $replace!=='1')) throw new \InvalidArgumentException('Invalid request.');
            if ($op==='status' && ($replace!==null || $raw!==null)) throw new \InvalidArgumentException('Unexpected fields.');
            if ($op==='save') {
                if (!is_string($raw) || strlen($raw)>2000) throw new \InvalidArgumentException('Invalid credential.');
                $token=wp_unslash($raw);
            }
            if ($op==='save' && !in_array(self::exchange(self::request('status',$store)),['configured','missing'],true)) {
                throw new \RuntimeException('Credential channel not ready.');
            }
            $request=self::request($op,$store,$token,$replace==='1');
            unset($raw);
            $status=self::exchange($request);
            if (in_array($status,['saved','configured'],true)) {
                // Persist only the non-secret store name, not ARN, version, token or response.
                update_option(self::OPTION,$store,false);
            }
        } catch (\Throwable) {
            $status='blocked';
        } finally {
            unset($request['token'],$raw);
            if (is_string($token) && function_exists('sodium_memzero')) sodium_memzero($token);
            unset($token,$request);
        }
        set_transient(self::resultKey(),$status,60);
        wp_safe_redirect(admin_url('admin.php?page='.self::SLUG),303);
        exit;
    }

    public static function render(): void
    {
        self::guard();
        nocache_headers();
        $store=self::storeName();
        // A socket alone is not proof of an operational Secrets Manager session.
        // Metadata-only AWS preflight: no token is sent and Dropi is never called.
        $connection=self::available()?self::exchange(self::request('status',$store)):'blocked';
        $ready=in_array($connection,['configured','missing'],true);
        $result=get_transient(self::resultKey());
        delete_transient(self::resultKey());
        $notices=[
            'saved'=>'Credencial guardada en Secrets Manager. Comprueba la configuración antes de continuar.',
            'configured'=>'Se encontró una versión vigente de la credencial. La autenticación con Dropi aún no se ha probado.',
            'missing'=>'No existe una credencial para esta instalación.',
            'exists'=>'Ya existe una credencial. Para sustituirla debes confirmar expresamente el reemplazo.',
            'store-mismatch'=>'La credencial pertenece a otra tienda. No se modificó.',
            'blocked'=>'Operación bloqueada. Revisa HTTPS, el servicio privado y los datos ingresados.',
            'uncertain'=>'No se pudo confirmar la operación. Comprueba el estado antes de intentar otra vez.',
        ];
        echo '<div class="wrap bk-intel">';
        echo AdminCharts::header('Conexión Dropi','Configura la credencial del lector aislado de Bakatá Intelligence.',
            AdminCharts::badge($ready?'Canal privado disponible':'Canal no disponible',$ready?'success':'warning'));
        if (is_string($result) && isset($notices[$result])) {
            echo '<div role="status" class="notice notice-'.(in_array($result,['saved','configured'],true)?'success':'warning').'"><p>'.esc_html($notices[$result]).'</p></div>';
        }
        echo '<div class="bk-kpis">';
        echo AdminCharts::kpis([
            ['label'=>'Almacenamiento','value'=>'Secrets Manager','hint'=>'No se guarda el token en WordPress','tone'=>'primary'],
            ['label'=>'Canal local','value'=>$ready?'Disponible':'Pendiente','hint'=>'HTTPS, PHP protegido y metadatos de Secrets Manager','tone'=>$ready?'success':'warning'],
            ['label'=>'Prueba real','value'=>'Pendiente','hint'=>'Requiere autorización y egreso verificado','tone'=>'warning'],
        ]);
        echo '</div><section class="bk-card"><h2>Credencial de integración</h2>';
        echo '<p>Usa el token generado en Dropi y el nombre de tu tienda. El identificador interno del lector se asigna automáticamente. El token no volverá a mostrarse.</p>';
        if (!$ready) echo '<p role="status">El formulario se habilitará cuando HTTPS, la protección de errores de PHP y el acceso de metadatos a Secrets Manager estén verificados.</p>';
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'" autocomplete="off"><fieldset'.($ready?'':' disabled').'>';
        echo '<input type="hidden" name="action" value="'.self::ACTION.'"><input type="hidden" name="bk_op" value="save">';
        wp_nonce_field(self::ACTION,'bk_dropi_nonce',false);
        echo '<p><label for="bk-dropi-store"><strong>Nombre de la tienda</strong></label></p>';
        echo '<input id="bk-dropi-store" name="bk_store" type="text" maxlength="64" placeholder="bakata.store" required value="'.esc_attr($store).'">';
        echo '<p><label for="bk-dropi-token"><strong>Token de integración</strong></label></p>';
        echo '<input id="bk-dropi-token" name="bk_token" type="password" class="regular-text" maxlength="1000" required autocomplete="new-password" spellcheck="false" aria-describedby="bk-dropi-token-help">';
        echo '<p id="bk-dropi-token-help" class="description">Se transmite al servicio privado. Nunca se devuelve al navegador.</p>';
        if ($connection==='configured') echo '<p><label><input type="checkbox" name="bk_replace" value="1"> Confirmo sustituir la credencial existente de esta misma tienda.</label></p>';
        echo '<p><button type="submit" class="button button-primary">Guardar token</button></p></fieldset></form></section>';
        echo '<section class="bk-card"><h2>Comprobar configuración</h2>';
        echo '<p>Verifica únicamente la existencia y versión vigente en Secrets Manager; no realiza solicitudes al proveedor.</p>';
        echo '<form method="post" action="'.esc_url(admin_url('admin-post.php')).'"><fieldset'.($ready?'':' disabled').'>';
        echo '<input type="hidden" name="action" value="'.self::ACTION.'"><input type="hidden" name="bk_op" value="status">';
        wp_nonce_field(self::ACTION,'bk_dropi_nonce',false);
        echo '<label for="bk-dropi-check-store">Nombre de la tienda</label> <input id="bk-dropi-check-store" name="bk_store" type="text" maxlength="64" placeholder="bakata.store" required value="'.esc_attr($store).'"> ';
        echo '<button type="submit" class="button">Comprobar configuración</button></fieldset></form></section>';
        echo '<section class="bk-card"><h2>Prueba de catálogo</h2><p>Primera prueba: hasta 3 páginas de 10 productos, en modo de solo lectura. No crea pedidos ni productos comerciales.</p>';
        echo '<button class="button" type="button" disabled aria-describedby="bk-dropi-test-help">Probar conexión con Dropi</button>';
        echo '<p id="bk-dropi-test-help">Pendiente de habilitación del piloto real. Guardar el token no inicia una captura.</p></section></div>';
    }
}

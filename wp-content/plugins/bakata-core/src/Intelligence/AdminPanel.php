<?php
declare(strict_types=1);

namespace Bakata\Core\Intelligence;

final class AdminPanel
{
    public const CAPABILITY = 'manage_options';
    public const SLUG = 'bakata-intelligence';
    /** Admin pages that load the Intelligence stylesheet. */
    public const PAGES = ['bakata-intelligence', 'bakata-visible-catalog', 'bakata-catalog-review', 'bakata-alert-dashboard',
        'bakata-commercial-center', 'bakata-operational-center', 'bakata-marketing-center',
        'bakata-marketing-portfolio', 'bakata-market', 'bakata-analytics', 'bakata-funnel', 'bakata-dropi-connection'];

    public static function register(): void
    {
        add_action('admin_menu', [self::class, 'menu']);
        add_action('admin_post_bakata_intelligence_preview', [self::class, 'upload']);
        add_action('admin_post_bakata_intelligence_clear', [self::class, 'clear']);
    }

    public static function menu(): void
    {
        add_menu_page('Bakatá Intelligence', 'Bakatá Intelligence', self::CAPABILITY, self::SLUG,
            [self::class, 'render'], 'dashicons-chart-area', 58);
    }

    private static function guard(): void
    {
        if (!current_user_can(self::CAPABILITY)) {
            wp_die('Acceso no autorizado.', '', ['response' => 403]);
        }
    }

    private static function key(): string
    {
        return 'bk_int_preview_' . get_current_user_id();
    }

    private static function redirect(string $notice): void
    {
        wp_safe_redirect(add_query_arg(['page' => self::SLUG, 'bk_notice' => $notice], admin_url('admin.php')));
        exit;
    }

    public static function upload(): void
    {
        self::guard();
        if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
            wp_die('Método no permitido.', '', ['response' => 405]);
        }
        check_admin_referer('bakata_intelligence_preview', 'bk_int_upload_nonce');
        try {
            $file = $_FILES['snapshot'] ?? null;
            if (!is_array($file) || ($file['error'] ?? null) !== UPLOAD_ERR_OK
                || !is_string($file['tmp_name'] ?? null) || !is_uploaded_file($file['tmp_name'])
                || !is_int($file['size'] ?? null) || $file['size'] > PreviewSnapshot::MAX_BYTES) {
                throw new \InvalidArgumentException('Invalid upload.');
            }
            $json = file_get_contents($file['tmp_name'], false, null, 0, PreviewSnapshot::MAX_BYTES + 1);
            if (!is_string($json)) {
                throw new \InvalidArgumentException('Invalid upload.');
            }
            PreviewSnapshot::decode($json);
            // No media library, attachment, product or file persistence. User-local short-lived cache.
            set_transient(self::key(), $json, 15 * MINUTE_IN_SECONDS);
            if (get_transient(self::key()) !== $json) {
                throw new \RuntimeException('Preview cache unavailable.');
            }
        } catch (\Throwable $e) {
            self::redirect('invalid');
        }
        self::redirect('loaded');
    }

    public static function clear(): void
    {
        self::guard();
        if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
            wp_die('Método no permitido.', '', ['response' => 405]);
        }
        check_admin_referer('bakata_intelligence_clear', 'bk_int_clear_nonce');
        delete_transient(self::key());
        self::redirect('cleared');
    }

    private static function parameter(string $name): string
    {
        return isset($_GET[$name]) && is_string($_GET[$name])
            ? sanitize_text_field(wp_unslash($_GET[$name])) : '';
    }

    private static function score(?int $value): string
    {
        return $value === null ? 'Sin datos' : number_format($value / 100, 2, ',', '.');
    }

    private static function money(?int $value, string $currency): string
    {
        return $value === null ? 'Desconocido' : $currency . ' ' . number_format($value / 100, 2, ',', '.');
    }

    /** Executive summary uses local observed data, not the optional synthetic preview. */
    private static function executive(): void
    {
        $summary=null;
        try { $summary=VisibleCatalogPanel::summary(); } catch (\Throwable) { /* Distinguish unavailable from zero. */ }
        $fmt=static fn($n):string=>$n===null?'No disponible':number_format($n,0,',','.');
        $latest=$summary['latest']??null;
        echo '<section class="bk-executive" aria-label="Resumen ejecutivo"><h2>Resumen ejecutivo</h2><p class="bk-muted">Catálogo local observado · No es una medición de ventas ni de rentabilidad.</p>';
        echo AdminCharts::kpis([
            ['label'=>'Productos observados','value'=>$fmt($summary['products']??null),'hint'=>'Identidades distintas en el catálogo local'],
            ['label'=>'Observaciones guardadas','value'=>$fmt($summary['observations']??null),'hint'=>'Capturas históricas acumuladas'],
            ['label'=>'Última captura','value'=>$latest===null?($summary===null?'No disponible':'Sin capturas'):(new \DateTimeImmutable($latest))->setTimezone(new \DateTimeZone('America/Bogota'))->format('d/m/Y H:i'),'hint'=>'Hora de Colombia','tone'=>'muted'],
        ]);
        echo '<section class="bk-card bk-next-step"><div><h3>Próximo paso</h3><p>';
        echo $summary===null?'Consulta el estado del catálogo local.':($summary['products']===0?'Guarda observaciones del catálogo para iniciar el embudo.':'Consulta los candidatos y completa la evidencia de mercado, costos y logística antes de decidir.');
        echo '</p></div><div class="bk-product__actions"><a class="button button-primary" href="'.esc_url(admin_url('admin.php?page='.($summary!==null&&$summary['products']>0?'bakata-funnel':'bakata-visible-catalog'))).'">'.($summary!==null&&$summary['products']>0?'Abrir embudo':'Abrir catálogo').'</a><a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-market')).'">Radar de mercado</a></div></section></section>';
    }

    /** Actionable owner-side aggregate. Do not infer a task count from stale or synthetic snapshots. */
    private static function priorities(): void
    {
        $overview=null;
        try { $overview=VisibleCatalogPanel::observedOverview(time()); } catch (\Throwable) {}
        $url=static fn(string $status):string=>add_query_arg(['page'=>'bakata-funnel','bk_status'=>$status],admin_url('admin.php'));
        echo '<section class="bk-card" id="bk-commercial-priorities" aria-label="Prioridades comerciales"><h2>Prioridades comerciales</h2><p class="bk-muted">Colas del catálogo observado completo. Consultar no ejecuta investigaciones ni autoriza ventas.</p>';
        if ($overview===null) echo '<p role="status">Resumen comercial sin evidencia.</p>';
        else echo '<p class="bk-muted">Consulta UTC: '.esc_html($overview['captured_at']).'</p>';
        echo AdminCharts::queueLinks('Colas del catálogo observado',[
            ['label'=>'Por investigar','value'=>$overview['review']??'Sin evidencia','hint'=>'Abrir candidatos vigentes','url'=>$url('review'),'tone'=>'primary'],
            ['label'=>'Retenidos','value'=>$overview['retained']??'Sin evidencia','hint'=>'Consultar motivos de retención','url'=>$url('blocked'),'tone'=>'warning'],
        ]);
        echo '</section>';
    }

    /** Group existing routes by commercial task; keep all legacy page slugs and status readers. */
    private static function overview(): void
    {
        $groups=[
            'Catálogo'=>[
                ['bakata-visible-catalog','Catálogo Dropi','Observaciones e historial.',null],
            ],
            'Embudo'=>[
                ['bakata-funnel','Embudo de inteligencia','Candidatos y expedientes reales.',null],
            ],
            'Mercado'=>[
                ['bakata-market','Radar de mercado','Precios y comparables.',MarketPublishedView::class],
                ['bakata-alert-dashboard','Radar comercial','Alertas archivadas de precio y stock.',AlertDashboardPublishedView::class],
            ],
            'Rentabilidad'=>[
                ['bakata-catalog-review','Revisión de catálogo','Captura archivada y rentabilidad vinculada.',CatalogReviewPublishedView::class],
            ],
            'Experimentos'=>[
                ['bakata-commercial-center','Centro comercial','Decisiones y portafolio experimental.',null],
                ['bakata-operational-center','Centro operativo','Presupuesto y ciclo de producto.',OperationalPublishedView::class],
                ['bakata-marketing-center','Centro de marketing','Campañas y creatividades revisadas.',MarketingPublishedView::class],
                ['bakata-marketing-portfolio','Portafolio de marketing','Portafolio privado.',null],
            ],
            'Rendimiento'=>[
                ['bakata-analytics','Analítica avanzada','Consentimiento, medición y atribución.',null],
            ],
        ];
        $badges=['fresh'=>['Publicación al día','success'],'stale'=>['Publicación vencida','warning'],
            'missing'=>['Sin publicación','muted'],'invalid'=>['Publicación inválida','error']];
        echo '<section id="bk-commercial-workspaces"><h2>Espacios de trabajo</h2><p class="bk-muted">Las rutas existentes se agrupan por tarea. El estado de una publicación no acredita una decisión comercial.</p><div class="bk-modules">';
        foreach ($groups as $label=>$views) {
            echo '<section class="bk-card"><h3>'.esc_html($label).'</h3><ul>';
            foreach ($views as [$slug,$title,$description,$view]) {
                $badge=AdminCharts::badge(in_array($slug,['bakata-funnel','bakata-analytics','bakata-visible-catalog'],true)?'Consultar módulo':'Carga manual o revisión','muted');
                if ($view!==null) {
                    try {
                        if (class_exists($view) && $view::enabled()) {
                            $read=$view::read();
                            [$status,$tone]=$badges[$read['status']]??['Estado desconocido','muted'];
                            $badge=AdminCharts::badge($status,$tone);
                        } elseif (class_exists($view)) $badge=AdminCharts::badge('Automático no habilitado','muted');
                    } catch (\Throwable) { $badge=AdminCharts::badge('Estado no disponible','muted'); }
                }
                echo '<li><a href="'.esc_url(admin_url('admin.php?page='.$slug)).'"><strong>'.esc_html($title).'</strong></a><br><span class="bk-muted">'.esc_html($description).'</span><br>'.$badge.'</li>';
            }
            echo '</ul></section>';
        }
        echo '</div></section>';
    }

    public static function render(): void
    {
        self::guard();
        $labels = ['review-ready'=>'Listo para revisión','incomplete'=>'Incompleto','blocked'=>'Bloqueado'];
        $criteria = ['profitability'=>'Rentabilidad','demand'=>'Demanda','supplier_reliability'=>'Proveedor',
            'logistics'=>'Logística','advertising'=>'Publicidad','differentiation'=>'Diferenciación','return_risk'=>'Bajo riesgo de devolución'];
        $snapshot = null;
        $cached = get_transient(self::key());
        if (is_string($cached)) {
            try {
                $snapshot = PreviewSnapshot::decode($cached);
            } catch (\Throwable $e) {
                $snapshot = null;
            }
        }
        $notices = ['loaded'=>'Vista previa cargada.','invalid'=>'Archivo no válido o vista previa no disponible.',
            'cleared'=>'Vista previa eliminada.'];
        $notice = self::parameter('bk_notice');
        echo '<div class="wrap bk-intel">';
        echo AdminCharts::header('Bakatá Intelligence', 'Centro de inteligencia comercial: mercado, catálogo, rentabilidad, alertas y marketing. Solo lectura y revisión; no publica productos ni activa campañas.');
        if (isset($notices[$notice])) {
            echo '<div role="status" class="notice notice-info"><p>' . esc_html($notices[$notice]) . '</p></div>';
        }
        self::executive();
        self::priorities();
        self::overview();
        if (current_user_can('manage_woocommerce')) echo '<p><a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-bcc-inbox')).'">Centro de conversaciones · BCC WhatsApp</a></p>';
        if (class_exists(\Bakata\AgentDashboard\Dashboard::class)) echo '<p><a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-bba-dashboard')).'">Monitor de agentes · BBA</a></p>';
        echo '<details class="bk-card" id="bk-intel-diagnostics"><summary>Configuración y diagnóstico técnico</summary><p><a class="button" href="'.esc_url(admin_url('admin.php?page=bakata-dropi-connection')).'">Conexión Dropi</a></p>';
        DropifyDiagnostics::render();
        echo '</details><details class="bk-card" id="bk-intel-lab"'.($snapshot!==null||isset($notices[$notice])?' open':'').'><summary>Laboratorio técnico · datos sintéticos</summary><p class="bk-muted">No forma parte del catálogo observado ni de las decisiones comerciales.</p><section>';
        echo '<h2>Cargar evaluación offline</h2><form method="post" enctype="multipart/form-data" action="' . esc_url(admin_url('admin-post.php')) . '">';
        echo '<input type="hidden" name="action" value="bakata_intelligence_preview">';
        wp_nonce_field('bakata_intelligence_preview', 'bk_int_upload_nonce', false);
        echo '<label for="bk-snapshot">Snapshot JSON (máximo 256 KiB)</label> ';
        echo '<input id="bk-snapshot" name="snapshot" type="file" accept=".json,application/json" required> ';
        submit_button('Cargar vista previa', 'primary', 'bk_upload', false);
        echo '</form><p class="bk-muted">La vista previa es individual y caduca a los 15 minutos. No certifica la evidencia.</p></section>';
        if ($snapshot === null) {
            echo '<section class="bk-card"><h2>Sin evaluaciones cargadas</h2><p>Esta vista previa es opcional y utiliza datos simulados. Para consultar candidatos reales, abre el <a href="' . esc_url(admin_url('admin.php?page=bakata-funnel')) . '">embudo de inteligencia</a>.</p></section></details></div>';
            return;
        }
        $rows = $snapshot['rows'];
        $counts = array_fill_keys(array_keys($labels), 0);
        foreach ($rows as $row) {
            ++$counts[$row['status']];
        }
        echo '<form method="post" action="' . esc_url(admin_url('admin-post.php')) . '">';
        echo '<input type="hidden" name="action" value="bakata_intelligence_clear">';
        wp_nonce_field('bakata_intelligence_clear', 'bk_int_clear_nonce', false);
        submit_button('Eliminar vista previa', 'secondary', 'bk_clear', false);
        echo '</form><h2>Resumen de datos simulados</h2><p>Evaluación: ' . esc_html($snapshot['as_of']) . ' · Rúbrica: ' . esc_html($snapshot['rubric']) . '</p>';
        $tones = ['review-ready' => 'success', 'incomplete' => 'warning', 'blocked' => 'error'];
        $segments = [];
        foreach ($labels as $key => $label) {
            $segments[] = ['label' => $label, 'value' => $counts[$key], 'tone' => $tones[$key]];
        }
        $scored = array_values(array_filter($rows, static fn($r) => $r['score_bp'] !== null));
        echo '<div class="bk-grid"><section class="bk-card">' . AdminCharts::donut('Estado de las evaluaciones', $segments) . '</section>';
        echo '<section class="bk-card">' . AdminCharts::bars('Puntos por candidato (sobre 100)', array_map(static fn($r) => [
            'label' => $r['title'], 'value' => intdiv((int)$r['score_bp'], 100),
            'display' => number_format($r['score_bp'] / 100, 2, ',', '.'), 'tone' => $tones[$r['status']]], $scored)) . '</section></div>';
        echo '<p>Total: <strong>' . esc_html((string) count($rows)) . '</strong>';
        foreach ($labels as $key => $label) {
            echo ' · ' . esc_html($label) . ': <strong>' . esc_html((string) $counts[$key]) . '</strong>';
        }
        echo '</p>';
        $query = substr(self::parameter('s'), 0, 120);
        $status = self::parameter('status');
        $status = isset($labels[$status]) ? $status : '';
        echo '<form method="get" action="' . esc_url(admin_url('admin.php')) . '"><input type="hidden" name="page" value="' . esc_attr(self::SLUG) . '">';
        echo '<label for="bk-query">Buscar producto o fuente</label> <input id="bk-query" name="s" value="' . esc_attr($query) . '" maxlength="120"> ';
        echo '<label for="bk-status">Estado</label> <select id="bk-status" name="status"><option value="">Todos</option>';
        foreach ($labels as $key => $label) {
            echo '<option value="' . esc_attr($key) . '"' . selected($status, $key, false) . '>' . esc_html($label) . '</option>';
        }
        echo '</select> ';
        submit_button('Filtrar', 'secondary', 'bk_filter', false);
        echo '</form><h2>Candidatos</h2><div style="overflow-x:auto"><table class="widefat striped"><caption class="screen-reader-text">Evaluaciones sintéticas</caption>';
        echo '<thead><tr><th scope="col">Producto / fuente</th><th scope="col">Precio observado</th><th scope="col">Estado</th><th scope="col">Puntos / 100</th><th scope="col">Evidencia</th></tr></thead><tbody>';
        $filtered = PreviewSnapshot::filter($rows, $query, $status);
        foreach ($filtered as $row) {
            echo '<tr><td><strong>' . esc_html($row['title']) . '</strong><br>' . esc_html($row['source'] . ' / ' . $row['external_id']) . '</td>';
            echo '<td>' . esc_html(self::money($row['price_minor'], $row['currency'])) . '</td><td>' . esc_html($labels[$row['status']]) . '</td>';
            echo '<td>' . esc_html(self::score($row['score_bp'])) . '<br>Cobertura: ' . esc_html((string)$row['coverage_pct']) . '%</td>';
            echo '<td><details><summary>Ver evaluación</summary><p>Origen: ' . esc_html($row['url']) . '<br>Captura: ' . esc_html($row['observed_at']) . '</p>';
            if ($row['blockers'] !== []) {
                echo '<p>Bloqueos: ' . esc_html(implode(', ', $row['blockers'])) . '</p>';
            }
            echo '<ul>';
            foreach ($row['components'] as $component) {
                echo '<li><strong>' . esc_html($criteria[$component['criterion']]) . '</strong> (' . esc_html((string)$component['weight']) . '%): '
                    . esc_html(self::score($component['score_bp'])) . ' · ' . esc_html($component['reason'])
                    . ' · Ref: ' . esc_html($component['evidence_ref'] ?? 'Sin evidencia') . '</li>';
            }
            echo '</ul></details></td></tr>';
        }
        if ($filtered === []) {
            echo '<tr><td colspan="5">No hay candidatos para estos filtros.</td></tr>';
        }
        echo '</tbody></table></div><p>Listo para revisión no significa aprobado para publicar.</p></details></div>';
    }
}

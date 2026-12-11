<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Fixed presentation registry for Intelligence's existing admin pages.
 * Not a router or an authorization source: each page still owns its
 * WordPress registration, capability checks, POST actions and data.
 */
final class AdminNavigation
{
    private const ROUTES = [
        'bakata-intelligence'=>['nav_group'=>'Resumen','nav_label'=>'Resumen','workspace'=>null],
        'bakata-visible-catalog'=>['nav_group'=>'Productos','nav_label'=>'Catálogo','workspace'=>'Productos',
            'title'=>'Catálogo Dropi','description'=>'Observaciones e historial.','reader'=>null,'direct'=>true],
        'bakata-catalog-capture'=>['nav_group'=>'Productos','nav_label'=>'Captura','workspace'=>'Productos',
            'title'=>'Captura de productos','description'=>'Controlar la captura y consultar su progreso real.','reader'=>null,'direct'=>true],
        'bakata-catalog-review'=>['nav_group'=>'Productos','nav_label'=>'Evaluación','workspace'=>'Productos',
            'title'=>'Revisión de catálogo','description'=>'Captura archivada y rentabilidad vinculada.','reader'=>CatalogReviewPublishedView::class,'direct'=>false],
        'bakata-funnel'=>['nav_group'=>'Productos','nav_label'=>'Embudo','workspace'=>'Productos',
            'title'=>'Embudo de inteligencia','description'=>'Candidatos y expedientes reales.','reader'=>FunnelPublishedView::class,'direct'=>true],
        'bakata-market'=>['nav_group'=>'Mercado','nav_label'=>'Competencia y precios','workspace'=>'Mercado',
            'title'=>'Competencia y precios','description'=>'Comparables, precios y disponibilidad de captura vigente.','reader'=>MarketPublishedView::class,'direct'=>false],
        'bakata-alert-dashboard'=>['nav_group'=>'Mercado','nav_label'=>'Alertas','workspace'=>'Mercado',
            'title'=>'Alertas de mercado','description'=>'Señales archivadas de precio, stock y calidad de captura.','reader'=>AlertDashboardPublishedView::class,'direct'=>false],
        'bakata-marketing-center'=>['nav_group'=>'Marketing','nav_label'=>'Campañas y creatividades','workspace'=>'Marketing',
            'title'=>'Campañas y creatividades','description'=>'Experimento publicado y resultados publicitarios revisados.','reader'=>MarketingPublishedView::class,'direct'=>false],
        'bakata-marketing-portfolio'=>['nav_group'=>'Marketing','nav_label'=>'Portafolio','workspace'=>'Marketing',
            'title'=>'Portafolio de marketing','description'=>'Experimentos seleccionados y evaluación publicada coincidente.','reader'=>MarketingPortfolioView::class,'direct'=>false],
        'bakata-commercial-center'=>['nav_group'=>'Comercio','nav_label'=>'Decisiones','workspace'=>'Comercio',
            'title'=>'Decisiones comerciales','description'=>'Prioridades, riesgos y portafolio experimental.','reader'=>CommercialCenterPublishedView::class,'direct'=>false],
        'bakata-operational-center'=>['nav_group'=>'Comercio','nav_label'=>'Operaciones','workspace'=>'Comercio',
            'title'=>'Operaciones comerciales','description'=>'Presupuesto, ciclo de producto y seguimiento de experimentos.','reader'=>OperationalPublishedView::class,'direct'=>false],
        'bakata-bcc-inbox'=>['nav_group'=>'Comercio','nav_label'=>'WhatsApp','workspace'=>'Comercio',
            'title'=>'BCC WhatsApp','description'=>'Conversaciones y atención al cliente.','reader'=>null,'direct'=>true],
        'bakata-analytics'=>['nav_group'=>'Analítica','nav_label'=>'Medición y atribución','workspace'=>'Analítica',
            'title'=>'Analítica avanzada','description'=>'Eventos observados, atribución, rentabilidad y privacidad; sin estimaciones globales.','reader'=>null,'direct'=>true],
        'bakata-dropi-connection'=>['nav_group'=>'Configuración','nav_label'=>'Integraciones','workspace'=>null],
    ];

    /** Presentation allowlist only. No database, network or WordPress dependency. */
    public static function contains(string $page): bool
    {
        return isset(self::ROUTES[$page]);
    }

    public static function pages(): array
    {
        return array_keys(self::ROUTES);
    }

    /** Presentation-only capability mapping; original page guards remain authoritative. */
    public static function capability(string $page): ?string
    {
        if (!self::contains($page)) return null;
        return $page==='bakata-bcc-inbox'?'manage_woocommerce':'manage_options';
    }

    public static function group(string $page): ?string
    {
        return self::ROUTES[$page]['nav_group']??null;
    }

    /** Filter links by the same capabilities as their registered destinations. */
    public static function groups(?callable $can=null): array
    {
        $groups=[];
        foreach (self::ROUTES as $slug=>$route) {
            if ($can!==null && !$can(self::capability($slug))) continue;
            $groups[$route['nav_group']][$slug]=$route['nav_label'];
        }
        return $groups;
    }

    /** First accessible route per module, preserving module order. */
    public static function modules(?callable $can=null): array
    {
        $modules=[];
        foreach (self::groups($can) as $label=>$links) $modules[$label]=array_key_first($links);
        return $modules;
    }

    /** Compact only already registered submenu entries; preserve unknown/third-party entries. */
    public static function compactEntries(array $entries): array
    {
        $known=[];$other=[];$result=[];
        foreach ($entries as $entry) {
            $slug=$entry[2]??null;
            if (is_string($slug) && self::contains($slug)) $known[$slug]=$entry;
            else $other[]=$entry;
        }
        foreach (self::groups() as $label=>$links) {
            foreach ($links as $slug=>$_) {
                if (!isset($known[$slug])) continue;
                $entry=$known[$slug];$entry[0]=$label;$result[]=$entry;break;
            }
        }
        return array_merge($result,$other);
    }

    /** Home destinations only; overview and configuration are intentionally excluded. */
    public static function workspaces(?callable $can=null): array
    {
        $groups=[];
        foreach (self::ROUTES as $slug=>$route) {
            if ($route['workspace']!==null && ($can===null || $can(self::capability($slug)))) {
                $groups[$route['workspace']][$slug]=[
                    'title'=>$route['title'],'description'=>$route['description'],
                    'reader'=>$route['reader'],'direct'=>$route['direct'],
                ];
            }
        }
        return $groups;
    }
}

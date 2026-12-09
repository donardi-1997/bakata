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
        'bakata-intelligence'=>['nav_group'=>'Resumen y catálogo','nav_label'=>'Inicio','workspace'=>null],
        'bakata-visible-catalog'=>['nav_group'=>'Resumen y catálogo','nav_label'=>'Catálogo Dropi','workspace'=>'Catálogo',
            'title'=>'Catálogo Dropi','description'=>'Observaciones e historial.','reader'=>null,'direct'=>true],
        'bakata-catalog-capture'=>['nav_group'=>'Resumen y catálogo','nav_label'=>'Captura de productos','workspace'=>'Catálogo',
            'title'=>'Captura de productos','description'=>'Controlar la captura y consultar su progreso real.','reader'=>null,'direct'=>true],
        'bakata-funnel'=>['nav_group'=>'Resumen y catálogo','nav_label'=>'Embudo','workspace'=>'Embudo',
            'title'=>'Embudo de inteligencia','description'=>'Candidatos y expedientes reales.','reader'=>FunnelPublishedView::class,'direct'=>true],
        'bakata-market'=>['nav_group'=>'Mercado y rentabilidad','nav_label'=>'Mercado','workspace'=>'Mercado',
            'title'=>'Radar de mercado','description'=>'Precios y comparables.','reader'=>MarketPublishedView::class,'direct'=>false],
        'bakata-alert-dashboard'=>['nav_group'=>'Mercado y rentabilidad','nav_label'=>'Alertas','workspace'=>'Mercado',
            'title'=>'Radar comercial','description'=>'Alertas archivadas de precio y stock.','reader'=>AlertDashboardPublishedView::class,'direct'=>false],
        'bakata-catalog-review'=>['nav_group'=>'Mercado y rentabilidad','nav_label'=>'Catálogo y costos','workspace'=>'Rentabilidad',
            'title'=>'Revisión de catálogo','description'=>'Captura archivada y rentabilidad vinculada.','reader'=>CatalogReviewPublishedView::class,'direct'=>false],
        'bakata-commercial-center'=>['nav_group'=>'Experimentos','nav_label'=>'Decisiones','workspace'=>'Experimentos',
            'title'=>'Centro comercial','description'=>'Decisiones y portafolio experimental.','reader'=>CommercialCenterPublishedView::class,'direct'=>false],
        'bakata-operational-center'=>['nav_group'=>'Experimentos','nav_label'=>'Operaciones','workspace'=>'Experimentos',
            'title'=>'Centro operativo','description'=>'Presupuesto y ciclo de producto.','reader'=>OperationalPublishedView::class,'direct'=>false],
        'bakata-marketing-center'=>['nav_group'=>'Experimentos','nav_label'=>'Marketing','workspace'=>'Experimentos',
            'title'=>'Centro de marketing','description'=>'Campañas y creatividades revisadas.','reader'=>MarketingPublishedView::class,'direct'=>false],
        'bakata-marketing-portfolio'=>['nav_group'=>'Experimentos','nav_label'=>'Portafolio','workspace'=>'Experimentos',
            'title'=>'Portafolio de marketing','description'=>'Portafolio privado.','reader'=>MarketingPortfolioView::class,'direct'=>false],
        'bakata-analytics'=>['nav_group'=>'Rendimiento','nav_label'=>'Analítica','workspace'=>'Rendimiento',
            'title'=>'Analítica avanzada','description'=>'Consentimiento, medición y atribución.','reader'=>null,'direct'=>true],
        'bakata-dropi-connection'=>['nav_group'=>'Configuración','nav_label'=>'Conexión Dropi','workspace'=>null],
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

    /** Shared header groups, retaining existing order and short labels. */
    public static function groups(): array
    {
        $groups=[];
        foreach (self::ROUTES as $slug=>$route) {
            $groups[$route['nav_group']][$slug]=$route['nav_label'];
        }
        return $groups;
    }

    /** Home destinations only; overview and configuration are intentionally excluded. */
    public static function workspaces(): array
    {
        $groups=[];
        foreach (self::ROUTES as $slug=>$route) {
            if ($route['workspace']!==null) {
                $groups[$route['workspace']][$slug]=[
                    'title'=>$route['title'],'description'=>$route['description'],
                    'reader'=>$route['reader'],'direct'=>$route['direct'],
                ];
            }
        }
        return $groups;
    }
}

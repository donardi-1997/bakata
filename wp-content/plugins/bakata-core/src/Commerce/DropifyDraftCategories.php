<?php
declare(strict_types=1);
namespace Bakata\Core\Commerce;

final class DropifyDraftCategories
{
    public static function specific(array $labels): array
    {
        $result=[];
        foreach (array_slice($labels,0,100) as $label) {
            if (!is_string($label)) { continue; }
            $name=sanitize_text_field($label);
            $slug=sanitize_title($name);
            if ($name==='' || strlen($name)>200 || $slug==='' || in_array($slug,[
                'otro','otros','otra','otras','sin-categoria','sin-categorizar','uncategorized','general','varios','varias','all','todos','todas','other','others'
            ],true)) { continue; }
            $result[$slug]=$name;
        }
        return array_values($result);
    }

    public static function resolve(array $labels): array
    {
        $specific=self::specific($labels);
        $matches=[];
        $default=(int)get_option('default_product_cat',0);
        foreach ($specific as $name) {
            $term=get_term_by('name',$name,'product_cat');
            if ($term instanceof \WP_Term && (int)$term->term_id!==$default) {
                $matches[]=(int)$term->term_id;
            }
        }
        $matches=array_values(array_unique($matches));
        if ($matches) { return $matches; }
        if (count($specific)!==1 || !current_user_can('manage_product_terms')) { return []; }
        $name=$specific[0];
        $created=wp_insert_term($name,'product_cat');
        if (is_wp_error($created)) {
            if ($created->get_error_code()!=='term_exists') { return []; }
            $term=get_term((int)$created->get_error_data('term_exists'),'product_cat');
        } else {
            $term=get_term((int)$created['term_id'],'product_cat');
        }
        if (!$term instanceof \WP_Term || (int)$term->term_id===$default
            || sanitize_title($term->name)!==sanitize_title($name)) { return []; }
        return [(int)$term->term_id];
    }
}

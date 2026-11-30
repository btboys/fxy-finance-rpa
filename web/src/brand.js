// 品牌名：构建时 VITE_BRAND_NAME 环境变量指定，默认纷析云
export const BRAND = import.meta.env.VITE_BRAND_NAME || "纷析云";
export const APP_NAME = `${BRAND}旧账导入`;
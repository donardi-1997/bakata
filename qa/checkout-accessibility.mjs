import { chromium } from 'playwright';
import { checkoutAccessibility } from './bth/checkout-accessibility-case.mjs';

const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  await checkoutAccessibility(page);
} finally {
  await browser.close();
}

package org.fotothiki

import android.content.Context
import android.graphics.*
import android.view.View

// The approved illustration, with different light for the simulated library.
class Harbour(context: Context, private val index: Int) : View(context) {
    var cloud = false
    var zoom = false

    override fun onDraw(canvas: Canvas) = with(canvas) {
        val colours = listOf("486e94 ffcb95 6495a2 173549","434056 f69268 986261 342838",
            "5599b1 f5e6ca 4d969b 0e3944","344064 d7a29c 536487 1f243a",
            "879499 e5e3d3 859895 37464c")[index%5].split(" ").map { Color.parseColor("#$it") }.toIntArray()
        val p = Paint(Paint.ANTI_ALIAS_FLAG)
        save()
        val scale = maxOf(width/600f,height/400f) * if (zoom) 1.7f else 1f
        translate((width-scale*600)/2,(height-scale*400)/2)
        scale(scale,scale)
        p.shader = LinearGradient(0f,0f,0f,400f,colours,floatArrayOf(0f,.54f,.55f,1f),Shader.TileMode.CLAMP)
        drawRect(0f,0f,600f,400f,p)
        p.shader = null
        p.color = 0xffffeac1.toInt()
        val sun = if (index == 0) 215f else 84f+index*93%430
        drawCircle(sun,65f+index*17%92,31f,p)
        fun shape(colour: Int, vararg coords: Int) {
            p.color = colour
            val path = Path()
            path.moveTo(coords[0].toFloat(),coords[1].toFloat())
            for (i in 2 until coords.size step 2) path.lineTo(coords[i].toFloat(),coords[i+1].toFloat())
            drawPath(path,p)
        }
        shape((colours[3] and 0xffffff) or 0x60000000,0,180,62,157,93,163,145,146,228,198,263,186,330,210,451,155,490,170,564,129,600,132,600,221,0,221)
        shape(colours[3],0,155,127,203,251,222,0,222)
        shape(colours[3],600,189,508,195,480,210,362,222,600,222)
        repeat(95) {
            val x = if (it%3 == 0) sun-35+it*43%60 else (it*137%600).toFloat()
            val y = 226f+it*53%174
            p.color = if (it%3 == 0) 0x7affebba else 0x24ffebba
            drawRect(x,y,x+6+it*19%45,y+1+it%3,p)
        }
        translate(if (index==0) 310f else 140f+index*79%330,286f)
        shape(0xff231f25.toInt(),-78,-9,78,-9,51,10,-48,10)
        drawRect(-2f,-151f,2f,-8f,p)
        shape(0xfffff2d6.toInt(),-5,-139,-5,-19,-65,-19,-27,-83)
        shape(0xffdfb183.toInt(),7,-117,64,-21,7,-21)
        shape(0x65171e28,-51,18,53,18,21,25,-28,25,42,34,-11,34)
        restore()
        if (cloud) drawCloud(canvas)
    }
}

/** The same badge on the library thumbnails and the demo. */
fun View.drawCloud(canvas: Canvas) = with(canvas) {
    val p = Paint(Paint.ANTI_ALIAS_FLAG)
    val d = resources.displayMetrics.density
    p.color = 0xaa000000.toInt()
    drawRoundRect(width-35*d, height-28*d, width-5*d,height-5*d,5*d,5*d,p)
    p.color = Color.WHITE
    p.textSize = 17*d
    drawText("☁",width-29*d,height-11*d,p)
}
